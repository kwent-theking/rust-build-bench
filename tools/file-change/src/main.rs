//! Prints what `file_change` says of a file in each given folder.
fn main() {
    for dir in std::env::args().skip(1) {
        let file = std::path::Path::new(&dir).join("probe");
        std::fs::write(&file, "x").unwrap();
        println!("{dir}: {:?}", fc::file_change::file_change(&fc::file_change::open(&file).unwrap()));
    }
}
