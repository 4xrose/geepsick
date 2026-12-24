fn main() {
    // main.rs embeds resources/gagaa_bridge.exe with include_bytes! — rebuild when it changes.
    println!("cargo:rerun-if-changed=resources/gagaa_bridge.exe");
    tauri_build::build()
}
