use base64::{engine::general_purpose::STANDARD, Engine};

/// Graph exports are at most a few megabytes; anything past this is a runaway
/// payload rather than a figure the user asked to save.
const MAX_PAYLOAD_BYTES: usize = 64 * 1024 * 1024;

/// The webview only ever asks to save these formats (see src/lib/save.ts).
const ALLOWED_EXTENSIONS: [&str; 5] = ["png", "svg", "pdf", "csv", "txt"];

/// Writes exported graph bytes (base64 payload) to a path chosen in the native
/// save dialog. Keeping the write in Rust avoids filesystem-scope juggling and
/// keeps the path out of the webview beyond the dialog result.
/// Largest workspace document the open dialog will read.
const MAX_TEXT_BYTES: u64 = 5_000_000;

fn has_allowed_read_extension(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    lower.ends_with(".json") || lower.ends_with(".txt")
}

#[tauri::command]
fn read_text_file(path: String) -> Result<String, String> {
    if path.trim().is_empty() {
        return Err("No file path was provided.".into());
    }
    if !has_allowed_read_extension(&path) {
        return Err(format!(
            "Refusing to read \"{path}\": workspaces must be .json or .txt."
        ));
    }
    let metadata = std::fs::metadata(&path)
        .map_err(|error| format!("Could not open {path}: {error}"))?;
    if !metadata.is_file() {
        return Err("That path is not a file.".into());
    }
    if metadata.len() > MAX_TEXT_BYTES {
        return Err("That workspace is larger than 5 MB.".into());
    }
    std::fs::read_to_string(&path).map_err(|error| format!("Could not read {path}: {error}"))
}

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

// ---------------------------------------------------------------------------
// Off-main-thread compute
//
// Matrix powers run on a blocking thread so the webview keeps painting. The
// entry point validates its input and returns Result: no user input can reach
// an unwrap or a panic.
// ---------------------------------------------------------------------------

const MAX_MATRIX_DIM: usize = 16;
const MAX_MATRIX_EXPONENT: i64 = 32;

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct MatrixPowerRequest {
    matrix: Vec<Vec<f64>>,
    exponent: i64,
}

fn multiply(left: &[Vec<f64>], right: &[Vec<f64>]) -> Vec<Vec<f64>> {
    let n = left.len();
    (0..n)
        .map(|row| {
            (0..n)
                .map(|column| {
                    left[row]
                        .iter()
                        .enumerate()
                        .map(|(inner, value)| value * right[inner][column])
                        .sum()
                })
                .collect()
        })
        .collect()
}

fn matrix_power_blocking(request: MatrixPowerRequest) -> Result<Vec<Vec<f64>>, String> {
    let n = request.matrix.len();
    if n == 0 || n > MAX_MATRIX_DIM {
        return Err(format!(
            "Matrix power supports 1×1 through {MAX_MATRIX_DIM}×{MAX_MATRIX_DIM} matrices."
        ));
    }
    if request.matrix.iter().any(|row| row.len() != n) {
        return Err("Matrix power needs a square matrix.".into());
    }
    if request
        .matrix
        .iter()
        .flatten()
        .any(|value| !value.is_finite())
    {
        return Err("Matrix entries must be finite numbers.".into());
    }
    if !(0..=MAX_MATRIX_EXPONENT).contains(&request.exponent) {
        return Err(format!(
            "Exponent must be an integer from 0 to {MAX_MATRIX_EXPONENT}."
        ));
    }

    let mut result = vec![vec![0.0; n]; n];
    for (index, row) in result.iter_mut().enumerate() {
        row[index] = 1.0;
    }
    let mut base = request.matrix.clone();
    let mut exponent = request.exponent;
    while exponent > 0 {
        if exponent % 2 == 1 {
            result = multiply(&result, &base);
        }
        exponent /= 2;
        if exponent > 0 {
            base = multiply(&base, &base);
        }
    }
    if result.iter().flatten().any(|value| !value.is_finite()) {
        return Err("The result exceeds the double-precision range.".into());
    }
    Ok(result)
}

#[tauri::command]
async fn compute_matrix_power(request: MatrixPowerRequest) -> Result<Vec<Vec<f64>>, String> {
    tauri::async_runtime::spawn_blocking(move || matrix_power_blocking(request))
        .await
        .map_err(|error| error.to_string())?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            save_file_base64,
            read_text_file,
            compute_matrix_power
        ])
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
    fn text_workspace_round_trip() {
        let path = std::env::temp_dir().join("calcmaster-workspace-round-trip.json");
        std::fs::write(&path, b"{\"version\":2}").expect("write fixture");
        let text = read_text_file(path.to_string_lossy().into_owned()).expect("read should succeed");
        assert_eq!(text, "{\"version\":2}");
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn text_workspace_rejects_scripts_and_empty_paths() {
        let script = std::env::temp_dir().join("calcmaster-read-fixture.sh");
        std::fs::write(&script, b"#!/bin/sh\n").expect("write fixture");
        assert!(read_text_file(script.to_string_lossy().into_owned()).is_err());
        let _ = std::fs::remove_file(&script);
        assert!(read_text_file("   ".to_string()).is_err());
        let missing = std::env::temp_dir().join("calcmaster-missing-workspace.json");
        assert!(read_text_file(missing.to_string_lossy().into_owned()).is_err());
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

#[cfg(test)]
mod compute_tests {
    use super::*;

    #[test]
    fn matrix_powers_multiply_correctly() {
        let result = matrix_power_blocking(MatrixPowerRequest {
            matrix: vec![vec![1.0, 1.0], vec![0.0, 1.0]],
            exponent: 3,
        })
        .expect("power of a triangular matrix");
        assert_eq!(result, vec![vec![1.0, 3.0], vec![0.0, 1.0]]);
    }

    #[test]
    fn matrix_power_zero_is_the_identity() {
        let result = matrix_power_blocking(MatrixPowerRequest {
            matrix: vec![vec![4.0, 0.0], vec![0.0, 9.0]],
            exponent: 0,
        })
        .expect("identity");
        assert_eq!(result, vec![vec![1.0, 0.0], vec![0.0, 1.0]]);
    }

    #[test]
    fn matrix_power_validates_its_input() {
        let non_square = matrix_power_blocking(MatrixPowerRequest {
            matrix: vec![vec![1.0, 2.0], vec![3.0]],
            exponent: 2,
        });
        assert!(non_square.is_err());

        let negative = matrix_power_blocking(MatrixPowerRequest {
            matrix: vec![vec![1.0]],
            exponent: -1,
        });
        assert!(negative.is_err());

        let empty = matrix_power_blocking(MatrixPowerRequest {
            matrix: Vec::new(),
            exponent: 1,
        });
        assert!(empty.is_err());

        let not_finite = matrix_power_blocking(MatrixPowerRequest {
            matrix: vec![vec![f64::INFINITY]],
            exponent: 1,
        });
        assert!(not_finite.is_err());
    }
}
