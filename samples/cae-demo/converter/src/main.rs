//! 節点データの単位を変換する
mod units;

use std::fs;

/// 1行ずつ読み、mmをmに直す
fn convert(text: &str) -> String {
    let mut out = String::new();
    for line in text.lines() {
        match line.parse::<f64>() {
            Ok(v) => out.push_str(&format!("{}\n", units::mm_to_m(v))),
            Err(_) => out.push_str("0\n"),
        }
    }
    out
}

fn main() -> std::io::Result<()> {
    let text = fs::read_to_string("nodes.txt")?;
    fs::write("nodes_m.txt", convert(&text))?;
    Ok(())
}
