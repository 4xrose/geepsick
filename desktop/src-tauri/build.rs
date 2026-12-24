fn main() {
    // main.rs embeds resources/geepsick_bridge.exe with include_bytes! — rebuild when it changes.
    println!("cargo:rerun-if-changed=resources/geepsick_bridge.exe");
    tauri_build::build()
}
