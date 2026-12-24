#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{ChildStdin, Command, Stdio};
use std::sync::Mutex;

use tauri::{AppHandle, Emitter, Manager, State};

// The Python bridge, frozen by PyInstaller into a standalone exe and embedded here
// so the shipped desktop app is one file: gagaa.exe.
const BRIDGE_EXE: &[u8] = include_bytes!("../resources/gagaa_bridge.exe");

struct Backend {
    stdin: Mutex<Option<ChildStdin>>,
}

fn fnv1a64(data: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in data {
        h ^= *b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

/// Writable home for the bridge: chats, sessions, prefs, .env.
fn data_dir() -> PathBuf {
    if let Ok(p) = std::env::var("GAGAA_HOME") {
        if !p.trim().is_empty() {
            return PathBuf::from(p);
        }
    }
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        if !local.trim().is_empty() {
            return PathBuf::from(local).join("gagaa");
        }
    }
    std::env::temp_dir().join("gagaa")
}

/// Extract the embedded bridge to <home>/bin/gagaa_bridge_<hash>.exe, reusing an
/// existing copy when the bytes match. The hash in the name keeps a running old
/// instance's file untouched when a new build starts.
fn extract_bridge(home: &Path) -> Result<PathBuf, String> {
    let bin = home.join("bin");
    fs::create_dir_all(&bin).map_err(|e| format!("cannot create {}: {e}", bin.display()))?;
    let name = format!("gagaa_bridge_{:016x}.exe", fnv1a64(BRIDGE_EXE));
    let exe = bin.join(&name);
    let up_to_date = fs::metadata(&exe).map(|m| m.len() == BRIDGE_EXE.len() as u64).unwrap_or(false);
    if !up_to_date {
        let tmp = bin.join(format!("{name}.tmp"));
        fs::write(&tmp, BRIDGE_EXE).map_err(|e| format!("cannot write bridge: {e}"))?;
        if fs::rename(&tmp, &exe).is_err() {
            fs::copy(&tmp, &exe).map_err(|e| format!("cannot install bridge: {e}"))?;
            let _ = fs::remove_file(&tmp);
        }
    }
    // best-effort cleanup of older bridge builds (in-use files just fail silently)
    if let Ok(rd) = fs::read_dir(&bin) {
        for entry in rd.flatten() {
            let n = entry.file_name().to_string_lossy().to_string();
            if n.starts_with("gagaa_bridge_") && n.ends_with(".exe") && n != name {
                let _ = fs::remove_file(entry.path());
            }
        }
    }
    Ok(exe)
}

/// Dev escape hatch: GAGAA_AGENT_DIR pointing at a folder with bridge.py runs it
/// with system Python instead of the embedded exe.
fn dev_agent_dir() -> Option<PathBuf> {
    std::env::var("GAGAA_AGENT_DIR").ok().and_then(|p| {
        let pb = PathBuf::from(p);
        if pb.join("bridge.py").is_file() { Some(pb) } else { None }
    })
}

fn pipe_stdio(child: &mut std::process::Child, app: AppHandle) -> Result<ChildStdin, String> {
    let stdin = child.stdin.take().ok_or("no stdin from bridge")?;
    let stdout = child.stdout.take().ok_or("no stdout from bridge")?;
    let stderr = child.stderr.take();
    let app_out = app.clone();
    std::thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut buf: Vec<u8> = Vec::new();
        loop {
            buf.clear();
            match reader.read_until(b'\n', &mut buf) {
                Ok(0) => break,
                Ok(_) => {
                    let line = String::from_utf8_lossy(&buf).trim().to_string();
                    if line.is_empty() {
                        continue;
                    }
                    let _ = app_out.emit("backend", line);
                }
                Err(_) => break,
            }
        }
        let _ = app_out.emit("backend", "{\"ev\":\"backend_exit\"}");
    });
    if let Some(err) = stderr {
        std::thread::spawn(move || {
            let reader = BufReader::new(err);
            for line in reader.lines().map_while(Result::ok) {
                eprintln!("[bridge] {line}");
            }
        });
    }
    Ok(stdin)
}

fn spawn_backend(app: AppHandle) -> Result<ChildStdin, String> {
    let home = data_dir();
    fs::create_dir_all(&home).map_err(|e| format!("cannot create home {}: {e}", home.display()))?;

    if let Some(dir) = dev_agent_dir() {
        let python = std::env::var("GAGAA_PYTHON").unwrap_or_else(|_| "python".to_string());
        let mut cmd = Command::new(&python);
        cmd.arg("-u")
            .arg(dir.join("bridge.py"))
            .current_dir(&dir)
            .env("GAGAA_HOME", &home)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("could not start python ({python}): {e}"))?;
        return pipe_stdio(&mut child, app);
    }

    let exe = extract_bridge(&home)?;
    let mut cmd = Command::new(&exe);
    cmd.current_dir(&home)
        .env("GAGAA_HOME", &home)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("could not start embedded bridge ({}): {e}", exe.display()))?;
    pipe_stdio(&mut child, app)
}

#[tauri::command]
fn backend_send(state: State<'_, Backend>, msg: String) -> Result<(), String> {
    let mut guard = state.stdin.lock().map_err(|_| "stdin lock poisoned")?;
    let stdin = guard.as_mut().ok_or("backend is not running")?;
    stdin
        .write_all(msg.as_bytes())
        .map_err(|e| e.to_string())?;
    stdin.write_all(b"\n").map_err(|e| e.to_string())?;
    stdin.flush().map_err(|e| e.to_string())
}

#[tauri::command]
fn backend_restart(state: State<'_, Backend>, app: AppHandle) -> Result<(), String> {
    let stdin = spawn_backend(app)?;
    *state.stdin.lock().map_err(|_| "stdin lock poisoned")? = Some(stdin);
    Ok(())
}

#[tauri::command]
fn open_url(url: String) -> Result<(), String> {
    if !(url.starts_with("https://") || url.starts_with("http://")) {
        return Err("only http(s) urls can be opened".into());
    }
    #[cfg(windows)]
    {
        Command::new("cmd")
            .args(["/C", "start", "", &url])
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open").arg(&url).spawn().map_err(|e| e.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open").arg(&url).spawn().map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn agent_dir_path() -> String {
    data_dir().display().to_string()
}

fn main() {
    tauri::Builder::default()
        .manage(Backend {
            stdin: Mutex::new(None),
        })
        .setup(|app| {
            let handle = app.handle().clone();
            match spawn_backend(handle.clone()) {
                Ok(stdin) => {
                    *app.state::<Backend>().stdin.lock().unwrap() = Some(stdin);
                }
                Err(e) => {
                    eprintln!("backend spawn failed: {e}");
                    std::thread::spawn(move || {
                        std::thread::sleep(std::time::Duration::from_millis(500));
                        let _ = handle.emit("backend_boot_error", e);
                    });
                }
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            backend_send,
            backend_restart,
            open_url,
            agent_dir_path
        ])
        .run(tauri::generate_context!())
        .expect("error while running gagaa");
}
