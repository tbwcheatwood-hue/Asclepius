use base64::{engine::general_purpose::STANDARD, Engine};

/// Graph exports are at most a few megabytes; anything past this is a runaway
/// payload rather than a figure the user asked to save.
const MAX_PAYLOAD_BYTES: usize = 64 * 1024 * 1024;

/// The webview only ever asks to save these formats (see src/lib/save.ts).
const ALLOWED_EXTENSIONS: [&str; 5] = ["png", "svg", "pdf", "csv", "txt"];

/// Writes exported graph bytes (base64 payload) to a path chosen in the native
/// save dialog. Keeping the write in Rust avoids filesystem-scope juggling and
/// keeps the path out of the webview beyond the dialog result.
#[tauri::command]
fn save_file_base64(path: String, data: String) -> Result<(), String> {
    if path.trim().is_empty() {
        return Err("No destination path was provided.".into());
    }
    if !has_allowed_extension(&path) {
        return Err(format!(
            "Refusing to write \"{path}\": exports must end in .png, .svg, .pdf, .csv or .txt."
        ));
    }
    // Base64 is 4/3 of the payload, so reject before decoding: a bogus payload
    // should not be able to allocate hundreds of megabytes first.
    check_size(data.len() / 4 * 3)?;
    let bytes = STANDARD.decode(data).map_err(|error| error.to_string())?;
    check_size(bytes.len())?;
    write_bytes(&path, &bytes)
}

fn check_size(bytes: usize) -> Result<(), String> {
    if bytes > MAX_PAYLOAD_BYTES {
        return Err(format!(
            "The export is at least {} MB, above the {} MB limit.",
            bytes / (1024 * 1024),
            MAX_PAYLOAD_BYTES / (1024 * 1024)
        ));
    }
    Ok(())
}

fn has_allowed_extension(path: &str) -> bool {
    std::path::Path::new(path)
        .extension()
        .and_then(|extension| extension.to_str())
        .map(|extension| {
            let lower = extension.to_ascii_lowercase();
            ALLOWED_EXTENSIONS.contains(&lower.as_str())
        })
        .unwrap_or(false)
}

fn write_bytes(path: &str, bytes: &[u8]) -> Result<(), String> {
    std::fs::write(path, bytes).map_err(|error| error.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![save_file_base64])
        .run(tauri::generate_context!())
        .expect("error while running CalcMaster Pro");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_payload_is_written_to_disk() {
        let path = std::env::temp_dir().join("calcmaster-save-test.svg");
        let payload = STANDARD.encode(b"<svg xmlns=\"http://www.w3.org/2000/svg\"/>");
        save_file_base64(path.to_string_lossy().into_owned(), payload).expect("save should succeed");
        let read = std::fs::read(&path).expect("file should exist");
        assert!(read.starts_with(b"<svg"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn invalid_base64_is_rejected() {
        let path = std::env::temp_dir().join("calcmaster-save-invalid.svg");
        let result = save_file_base64(
            path.to_string_lossy().into_owned(),
            "!!! not base64 !!!".to_string(),
        );
        assert!(result.is_err());
        assert!(!path.exists());
    }

    #[test]
    fn oversized_payloads_are_rejected_before_writing() {
        assert!(check_size(MAX_PAYLOAD_BYTES).is_ok());
        assert!(check_size(MAX_PAYLOAD_BYTES + 1).is_err());
        let path = std::env::temp_dir().join("calcmaster-save-huge.png");
        let result = save_file_base64(
            path.to_string_lossy().into_owned(),
            "A".repeat((MAX_PAYLOAD_BYTES / 3 * 4) + 8),
        );
        assert!(result.is_err(), "oversized payload should be refused");
        assert!(!path.exists());
    }

    #[test]
    fn only_export_extensions_are_writable() {
        assert!(has_allowed_extension("/tmp/graph.png"));
        assert!(has_allowed_extension("/tmp/graph.PDF"));
        assert!(!has_allowed_extension("/tmp/authorized_keys"));
        assert!(!has_allowed_extension("/tmp/script.sh"));
        let path = std::env::temp_dir().join("calcmaster-save-blocked.sh");
        let result = save_file_base64(
            path.to_string_lossy().into_owned(),
            STANDARD.encode(b"#!/bin/sh\n"),
        );
        assert!(result.is_err(), "shell scripts are not an export format");
        assert!(!path.exists());
    }

    #[test]
    fn empty_destination_is_rejected() {
        assert!(save_file_base64("   ".to_string(), STANDARD.encode(b"x")).is_err());
    }
}
