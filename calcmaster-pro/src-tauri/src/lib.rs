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
// Heavy graph and matrix work runs on a blocking thread so the webview keeps
// painting. Every entry point validates its input and returns Result: no user
// input can reach an unwrap or a panic.
// ---------------------------------------------------------------------------

const MAX_INTEGRATION_EVALUATIONS: u64 = 5_000_000;
const MAX_MATRIX_DIM: usize = 16;
const MAX_MATRIX_EXPONENT: i64 = 32;
const MAX_MESH_RESOLUTION: usize = 200;
const MAX_EXPRESSION_BYTES: usize = 4000;
const MAX_NESTING: usize = 96;

#[derive(Clone, Copy, PartialEq, Eq)]
enum AngleMode {
    Rad,
    Deg,
    Grad,
}

impl AngleMode {
    fn parse(raw: Option<&str>) -> Result<Self, String> {
        match raw.unwrap_or("rad").to_ascii_lowercase().as_str() {
            "rad" | "radian" | "radians" => Ok(Self::Rad),
            "deg" | "degree" | "degrees" => Ok(Self::Deg),
            "grad" | "gradian" | "gradians" => Ok(Self::Grad),
            other => Err(format!(
                "Unknown angle mode \"{other}\"; expected rad, deg or grad."
            )),
        }
    }

    fn to_radians(self, value: f64) -> f64 {
        match self {
            Self::Rad => value,
            Self::Deg => value.to_radians(),
            Self::Grad => value * std::f64::consts::PI / 200.0,
        }
    }

    fn angle_from_radians(self, value: f64) -> f64 {
        match self {
            Self::Rad => value,
            Self::Deg => value.to_degrees(),
            Self::Grad => value * 200.0 / std::f64::consts::PI,
        }
    }
}

#[derive(Clone, Copy)]
enum BinaryOp {
    Add,
    Subtract,
    Multiply,
    Divide,
    Power,
}

enum Ast {
    Number(f64),
    Variable(usize),
    Negate(Box<Ast>),
    Binary(BinaryOp, Box<Ast>, Box<Ast>),
    Call(String, Vec<Ast>),
}

#[derive(Clone, PartialEq, Debug)]
enum Lexeme {
    Number(f64),
    Ident(String),
    Plus,
    Minus,
    Star,
    Slash,
    Caret,
    LParen,
    RParen,
    Comma,
}

fn tokenize(source: &str) -> Result<Vec<Lexeme>, String> {
    if source.len() > MAX_EXPRESSION_BYTES {
        return Err(format!(
            "Expression is longer than {MAX_EXPRESSION_BYTES} bytes."
        ));
    }
    let chars: Vec<char> = source.chars().collect();
    let mut tokens = Vec::new();
    let mut index = 0;
    while index < chars.len() {
        let current = chars[index];
        if current.is_whitespace() {
            index += 1;
            continue;
        }
        if current.is_ascii_digit()
            || (current == '.' && chars.get(index + 1).is_some_and(|c| c.is_ascii_digit()))
        {
            let start = index;
            while index < chars.len() && chars[index].is_ascii_digit() {
                index += 1;
            }
            if chars.get(index) == Some(&'.') {
                index += 1;
                while index < chars.len() && chars[index].is_ascii_digit() {
                    index += 1;
                }
            }
            if matches!(chars.get(index).copied(), Some('e') | Some('E')) {
                let mut lookahead = index + 1;
                if matches!(chars.get(lookahead).copied(), Some('+') | Some('-')) {
                    lookahead += 1;
                }
                if chars
                    .get(lookahead)
                    .is_some_and(|c| c.is_ascii_digit())
                {
                    index = lookahead;
                    while index < chars.len() && chars[index].is_ascii_digit() {
                        index += 1;
                    }
                }
            }
            let text: String = chars[start..index].iter().collect();
            let value = text
                .parse::<f64>()
                .map_err(|_| format!("Invalid number \"{text}\"."))?;
            tokens.push(Lexeme::Number(value));
            continue;
        }
        if current.is_alphabetic() {
            let start = index;
            while index < chars.len()
                && (chars[index].is_alphanumeric() || chars[index] == '_')
            {
                index += 1;
            }
            tokens.push(Lexeme::Ident(chars[start..index].iter().collect()));
            continue;
        }
        let lexeme = match current {
            '+' => Lexeme::Plus,
            '-' => Lexeme::Minus,
            '*' => Lexeme::Star,
            '/' => Lexeme::Slash,
            '^' => Lexeme::Caret,
            '(' => Lexeme::LParen,
            ')' => Lexeme::RParen,
            ',' => Lexeme::Comma,
            other => return Err(format!("Unexpected character \"{other}\" in the expression.")),
        };
        tokens.push(lexeme);
        index += 1;
    }
    if tokens.is_empty() {
        return Err("The expression is empty.".into());
    }
    if tokens.len() > MAX_EXPRESSION_BYTES {
        return Err("The expression has too many tokens.".into());
    }
    Ok(tokens)
}

struct ExpressionParser {
    tokens: Vec<Lexeme>,
    position: usize,
}

impl ExpressionParser {
    fn parse(tokens: Vec<Lexeme>) -> Result<Ast, String> {
        let mut parser = Self {
            tokens,
            position: 0,
        };
        let ast = parser.sum(0)?;
        if parser.position < parser.tokens.len() {
            return Err("Unexpected trailing input in the expression.".into());
        }
        Ok(ast)
    }

    fn peek(&self) -> Option<&Lexeme> {
        self.tokens.get(self.position)
    }

    fn advance(&mut self) -> Option<Lexeme> {
        let next = self.tokens.get(self.position).cloned();
        if next.is_some() {
            self.position += 1;
        }
        next
    }

    fn sum(&mut self, depth: usize) -> Result<Ast, String> {
        if depth > MAX_NESTING {
            return Err("Expression nests too deeply.".into());
        }
        let mut left = self.product(depth + 1)?;
        loop {
            match self.peek() {
                Some(Lexeme::Plus) => {
                    self.advance();
                    let right = self.product(depth + 1)?;
                    left = Ast::Binary(BinaryOp::Add, Box::new(left), Box::new(right));
                }
                Some(Lexeme::Minus) => {
                    self.advance();
                    let right = self.product(depth + 1)?;
                    left = Ast::Binary(BinaryOp::Subtract, Box::new(left), Box::new(right));
                }
                _ => return Ok(left),
            }
        }
    }

    fn product(&mut self, depth: usize) -> Result<Ast, String> {
        if depth > MAX_NESTING {
            return Err("Expression nests too deeply.".into());
        }
        let mut left = self.unary(depth + 1)?;
        loop {
            match self.peek() {
                Some(Lexeme::Star) => {
                    self.advance();
                    let right = self.unary(depth + 1)?;
                    left = Ast::Binary(BinaryOp::Multiply, Box::new(left), Box::new(right));
                }
                Some(Lexeme::Slash) => {
                    self.advance();
                    let right = self.unary(depth + 1)?;
                    left = Ast::Binary(BinaryOp::Divide, Box::new(left), Box::new(right));
                }
                _ => return Ok(left),
            }
        }
    }

    fn unary(&mut self, depth: usize) -> Result<Ast, String> {
        if depth > MAX_NESTING {
            return Err("Expression nests too deeply.".into());
        }
        match self.peek() {
            Some(Lexeme::Minus) => {
                self.advance();
                Ok(Ast::Negate(Box::new(self.unary(depth + 1)?)))
            }
            Some(Lexeme::Plus) => {
                self.advance();
                self.unary(depth + 1)
            }
            _ => self.power(depth + 1),
        }
    }

    fn power(&mut self, depth: usize) -> Result<Ast, String> {
        if depth > MAX_NESTING {
            return Err("Expression nests too deeply.".into());
        }
        let base = self.primary(depth + 1)?;
        if matches!(self.peek(), Some(Lexeme::Caret)) {
            self.advance();
            let exponent = self.unary(depth + 1)?;
            return Ok(Ast::Binary(
                BinaryOp::Power,
                Box::new(base),
                Box::new(exponent),
            ));
        }
        Ok(base)
    }

    fn primary(&mut self, depth: usize) -> Result<Ast, String> {
        if depth > MAX_NESTING {
            return Err("Expression nests too deeply.".into());
        }
        match self.advance() {
            Some(Lexeme::Number(value)) => Ok(Ast::Number(value)),
            Some(Lexeme::LParen) => {
                let inner = self.sum(depth + 1)?;
                match self.advance() {
                    Some(Lexeme::RParen) => Ok(inner),
                    _ => Err("Missing closing parenthesis.".into()),
                }
            }
            Some(Lexeme::Ident(name)) => {
                if matches!(self.peek(), Some(Lexeme::LParen)) {
                    self.advance();
                    let mut args = Vec::new();
                    if matches!(self.peek(), Some(Lexeme::RParen)) {
                        self.advance();
                    } else {
                        loop {
                            args.push(self.sum(depth + 1)?);
                            match self.advance() {
                                Some(Lexeme::Comma) => continue,
                                Some(Lexeme::RParen) => break,
                                _ => return Err(format!("Missing \")\" after {name}(…).")),
                            }
                        }
                    }
                    return Ok(Ast::Call(name.to_ascii_lowercase(), args));
                }
                match name.as_str() {
                    "x" => Ok(Ast::Variable(0)),
                    "y" => Ok(Ast::Variable(1)),
                    "t" => Ok(Ast::Variable(2)),
                    "pi" | "PI" => Ok(Ast::Number(std::f64::consts::PI)),
                    "e" => Ok(Ast::Number(std::f64::consts::E)),
                    "tau" => Ok(Ast::Number(std::f64::consts::TAU)),
                    "phi" => Ok(Ast::Number((1.0 + 5.0_f64.sqrt()) / 2.0)),
                    other => Err(format!("Unknown symbol \"{other}\".")),
                }
            }
            Some(other) => Err(format!("Unexpected token {other:?} in the expression.")),
            None => Err("The expression ends unexpectedly.".into()),
        }
    }
}

fn parse_expression(source: &str) -> Result<Ast, String> {
    ExpressionParser::parse(tokenize(source)?)
}

fn evaluate(ast: &Ast, variables: [f64; 3], mode: AngleMode, depth: usize) -> Result<f64, String> {
    if depth > MAX_NESTING {
        return Err("Expression nests too deeply.".into());
    }
    match ast {
        Ast::Number(value) => Ok(*value),
        Ast::Variable(index) => Ok(variables[*index]),
        Ast::Negate(inner) => Ok(-evaluate(inner, variables, mode, depth + 1)?),
        Ast::Binary(operator, left, right) => {
            let a = evaluate(left, variables, mode, depth + 1)?;
            let b = evaluate(right, variables, mode, depth + 1)?;
            match operator {
                BinaryOp::Add => Ok(a + b),
                BinaryOp::Subtract => Ok(a - b),
                BinaryOp::Multiply => Ok(a * b),
                BinaryOp::Divide => {
                    if b == 0.0 {
                        Err("Division by zero in the expression.".into())
                    } else {
                        Ok(a / b)
                    }
                }
                BinaryOp::Power => Ok(a.powf(b)),
            }
        }
        Ast::Call(name, args) => apply_function(name, args, variables, mode, depth),
    }
}

fn apply_function(
    name: &str,
    args: &[Ast],
    variables: [f64; 3],
    mode: AngleMode,
    depth: usize,
) -> Result<f64, String> {
    let mut values = Vec::with_capacity(args.len());
    for argument in args {
        values.push(evaluate(argument, variables, mode, depth + 1)?);
    }
    let first = *values
        .first()
        .ok_or_else(|| format!("Function \"{name}\" needs at least one argument."))?;
    match name {
        "sin" => Ok(mode.to_radians(first).sin()),
        "cos" => Ok(mode.to_radians(first).cos()),
        "tan" => Ok(mode.to_radians(first).tan()),
        "asin" => Ok(mode.angle_from_radians(first.asin())),
        "acos" => Ok(mode.angle_from_radians(first.acos())),
        "atan" => Ok(mode.angle_from_radians(first.atan())),
        "sinh" => Ok(first.sinh()),
        "cosh" => Ok(first.cosh()),
        "tanh" => Ok(first.tanh()),
        "exp" => Ok(first.exp()),
        "ln" => Ok(first.ln()),
        "log" | "log10" | "lg" => Ok(first.log10()),
        "log2" => Ok(first.log2()),
        "sqrt" => Ok(first.sqrt()),
        "cbrt" => Ok(first.cbrt()),
        "abs" => Ok(first.abs()),
        "floor" => Ok(first.floor()),
        "ceil" => Ok(first.ceil()),
        "round" => Ok(first.round()),
        "sign" => Ok(first.signum()),
        "atan2" => {
            let x = *values
                .get(1)
                .ok_or_else(|| "atan2 needs two arguments.".to_string())?;
            Ok(mode.angle_from_radians(first.atan2(x)))
        }
        "min" | "max" => {
            let reduce = |a: f64, b: f64| if name == "min" { a.min(b) } else { a.max(b) };
            Ok(values.iter().copied().reduce(reduce).unwrap_or(first))
        }
        other => Err(format!(
            "Function \"{other}\" is not supported by the desktop compute path."
        )),
    }
}

struct Integrand<'a> {
    ast: &'a Ast,
    mode: AngleMode,
    evaluations: u64,
}

impl Integrand<'_> {
    fn sample(&mut self, x: f64) -> Result<f64, String> {
        self.evaluations += 1;
        if self.evaluations > MAX_INTEGRATION_EVALUATIONS {
            return Err("The integral did not converge within the evaluation budget.".into());
        }
        let value = evaluate(self.ast, [x, 0.0, 0.0], self.mode, 0)?;
        if !value.is_finite() {
            return Err(format!("The integrand is undefined at x = {x}."));
        }
        Ok(value)
    }
}

fn simpson(integrand: &mut Integrand, a: f64, b: f64, n: usize) -> Result<f64, String> {
    let even = if n % 2 == 0 { n } else { n + 1 };
    let h = (b - a) / even as f64;
    let mut sum = integrand.sample(a)? + integrand.sample(b)?;
    for i in 1..even {
        let weight = if i % 2 == 0 { 2.0 } else { 4.0 };
        sum += integrand.sample(a + i as f64 * h)? * weight;
    }
    Ok(sum * h / 3.0)
}

fn adaptive_simpson(
    integrand: &mut Integrand,
    a: f64,
    b: f64,
    whole: f64,
    depth: u32,
    epsilon: f64,
) -> Result<f64, String> {
    let middle = (a + b) / 2.0;
    let left = simpson(integrand, a, middle, 2)?;
    let right = simpson(integrand, middle, b, 2)?;
    let delta = left + right - whole;
    if depth == 0 || delta.abs() <= 15.0 * epsilon {
        return Ok(left + right + delta / 15.0);
    }
    Ok(adaptive_simpson(
        integrand,
        a,
        middle,
        left,
        depth - 1,
        epsilon / 2.0,
    )? + adaptive_simpson(
        integrand,
        middle,
        b,
        right,
        depth - 1,
        epsilon / 2.0,
    )?)
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct IntegrateRequest {
    expression: String,
    a: f64,
    b: f64,
    #[serde(default)]
    angle_mode: Option<String>,
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct MatrixPowerRequest {
    matrix: Vec<Vec<f64>>,
    exponent: i64,
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct MeshRequest {
    expression: String,
    x_min: f64,
    x_max: f64,
    y_min: f64,
    y_max: f64,
    resolution: usize,
    #[serde(default)]
    angle_mode: Option<String>,
}

fn integrate_blocking(request: IntegrateRequest) -> Result<f64, String> {
    if !request.a.is_finite() || !request.b.is_finite() {
        return Err("Both integration bounds must be finite.".into());
    }
    if request.a == request.b {
        return Ok(0.0);
    }
    let mode = AngleMode::parse(request.angle_mode.as_deref())?;
    let ast = parse_expression(&request.expression)?;
    let mut integrand = Integrand {
        ast: &ast,
        mode,
        evaluations: 0,
    };
    let (a, b) = if request.a < request.b {
        (request.a, request.b)
    } else {
        (request.b, request.a)
    };
    // The coarse estimate must use the same two-panel scheme the recursion
    // refines: with four panels the children reused its nodes exactly, the
    // correction was always zero, and the unfined value was returned.
    let whole = simpson(&mut integrand, a, b, 2)?;
    let value = adaptive_simpson(&mut integrand, a, b, whole, 40, 1e-10)?;
    Ok(if request.a < request.b { value } else { -value })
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

fn mesh_blocking(request: MeshRequest) -> Result<Vec<Vec<f64>>, String> {
    let resolution = request.resolution;
    if !(2..=MAX_MESH_RESOLUTION).contains(&resolution) {
        return Err(format!(
            "Resolution must be between 2 and {MAX_MESH_RESOLUTION}."
        ));
    }
    for value in [request.x_min, request.x_max, request.y_min, request.y_max] {
        if !value.is_finite() {
            return Err("The surface domain must use finite bounds.".into());
        }
    }
    if request.x_min >= request.x_max || request.y_min >= request.y_max {
        return Err("Each axis needs a minimum below its maximum.".into());
    }
    let mode = AngleMode::parse(request.angle_mode.as_deref())?;
    let ast = parse_expression(&request.expression)?;
    let step = resolution as f64;
    let mut rows = Vec::with_capacity(resolution + 1);
    for row_index in 0..=resolution {
        let y = request.y_min + (request.y_max - request.y_min) * row_index as f64 / step;
        let mut row = Vec::with_capacity(resolution + 1);
        for column_index in 0..=resolution {
            let x = request.x_min
                + (request.x_max - request.x_min) * column_index as f64 / step;
            let value = evaluate(&ast, [x, y, 0.0], mode, 0).unwrap_or(f64::NAN);
            row.push(value);
        }
        rows.push(row);
    }
    Ok(rows)
}

#[tauri::command]
async fn compute_integrate(request: IntegrateRequest) -> Result<f64, String> {
    tauri::async_runtime::spawn_blocking(move || integrate_blocking(request))
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn compute_matrix_power(request: MatrixPowerRequest) -> Result<Vec<Vec<f64>>, String> {
    tauri::async_runtime::spawn_blocking(move || matrix_power_blocking(request))
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
async fn compute_mesh3d(request: MeshRequest) -> Result<Vec<Vec<f64>>, String> {
    tauri::async_runtime::spawn_blocking(move || mesh_blocking(request))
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
            compute_integrate,
            compute_matrix_power,
            compute_mesh3d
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

    fn integrate(expression: &str, a: f64, b: f64) -> Result<f64, String> {
        integrate_blocking(IntegrateRequest {
            expression: expression.to_string(),
            a,
            b,
            angle_mode: None,
        })
    }

    #[test]
    fn integrates_a_polynomial() {
        let value = integrate("x^2", 0.0, 1.0).expect("x^2 integrates");
        assert!((value - 1.0 / 3.0).abs() < 1e-8, "got {value}");
    }

    #[test]
    fn integrates_with_degree_mode() {
        // ∫₀^{90} sin(x°) dx = (180/π)(1 − cos 90°) = 180/π
        let value = integrate_blocking(IntegrateRequest {
            expression: "sin(x)".to_string(),
            a: 0.0,
            b: 90.0,
            angle_mode: Some("deg".to_string()),
        })
        .expect("sin integrates in degrees");
        let expected = 180.0 / std::f64::consts::PI;
        assert!((value - expected).abs() < 1e-6, "got {value}, expected {expected}");
    }

    #[test]
    fn reversed_bounds_flip_the_sign() {
        let forward = integrate("x", 0.0, 2.0).expect("forward");
        let backward = integrate("x", 2.0, 0.0).expect("backward");
        assert!((forward + backward).abs() < 1e-12);
    }

    #[test]
    fn singular_and_invalid_integrands_are_reported() {
        assert!(integrate("1/x", -1.0, 1.0).is_err());
        assert!(integrate("x +", 0.0, 1.0).is_err());
        assert!(integrate("mystery(x)", 0.0, 1.0).is_err());
        assert!(integrate("x", f64::NAN, 1.0).is_err());
    }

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

    fn mesh(expression: &str, resolution: usize) -> Result<Vec<Vec<f64>>, String> {
        mesh_blocking(MeshRequest {
            expression: expression.to_string(),
            x_min: 0.0,
            x_max: 1.0,
            y_min: 0.0,
            y_max: 1.0,
            resolution,
            angle_mode: None,
        })
    }

    #[test]
    fn mesh_has_one_extra_row_and_column() {
        let rows = mesh("x + y", 2).expect("mesh should build");
        assert_eq!(rows.len(), 3);
        assert!(rows.iter().all(|row| row.len() == 3));
        assert!((rows[0][0] - 0.0).abs() < 1e-12);
        assert!((rows[2][2] - 2.0).abs() < 1e-12);
        assert!((rows[1][2] - 1.5).abs() < 1e-12);
    }

    #[test]
    fn mesh_marks_undefined_values_as_nan() {
        let rows = mesh_blocking(MeshRequest {
            expression: "sqrt(x)".to_string(),
            x_min: -1.0,
            x_max: 1.0,
            y_min: 0.0,
            y_max: 1.0,
            resolution: 2,
            angle_mode: None,
        })
        .expect("mesh should build");
        assert!(rows[0][0].is_nan(), "sqrt(-1) is not real");
        assert!((rows[0][2] - 1.0).abs() < 1e-12);
    }

    #[test]
    fn mesh_validates_its_domain() {
        assert!(mesh("x", 1).is_err());
        assert!(mesh("x", MAX_MESH_RESOLUTION + 1).is_err());
        assert!(mesh("x +", 2).is_err());
        let reversed = mesh_blocking(MeshRequest {
            expression: "x".to_string(),
            x_min: 1.0,
            x_max: 0.0,
            y_min: 0.0,
            y_max: 1.0,
            resolution: 2,
            angle_mode: None,
        });
        assert!(reversed.is_err());
    }

    #[test]
    fn unknown_angle_modes_are_rejected() {
        let result = integrate_blocking(IntegrateRequest {
            expression: "x".to_string(),
            a: 0.0,
            b: 1.0,
            angle_mode: Some("turns".to_string()),
        });
        assert!(result.is_err());
    }
}
