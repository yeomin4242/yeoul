use std::{env, path::PathBuf, process::Command};
fn main() {
    println!("cargo:rerun-if-changed=native/AudioCapture.swift");
    println!("cargo:rerun-if-changed=native/ScreenSnapshots.swift");
    println!("cargo:rerun-if-changed=native/DocumentReader.swift");
    println!("cargo:rerun-if-changed=native/MeetingActivity.swift");
    println!("cargo:rerun-if-changed=native/CalendarEvents.swift");
    println!("cargo:rerun-if-changed=native/WindowPresentation.swift");
    println!("cargo:rerun-if-changed=native/CapturePermissions.swift");
    if env::var("CARGO_CFG_TARGET_OS").unwrap() == "macos" {
        let out = PathBuf::from(env::var("OUT_DIR").unwrap());
        let arch = if env::var("CARGO_CFG_TARGET_ARCH").unwrap() == "aarch64" {
            "arm64"
        } else {
            "x86_64"
        };
        let binaries = PathBuf::from("binaries");
        std::fs::create_dir_all(&binaries).unwrap();
        let reader = binaries.join(format!("document-reader-{}", env::var("TARGET").unwrap()));
        let pdf_status = Command::new("swiftc").args(["-parse-as-library", "-O", "-target", &format!("{arch}-apple-macosx13.0"), "native/DocumentReader.swift", "-framework", "PDFKit", "-framework", "AppKit", "-framework", "Vision", "-o"]).arg(reader).status().expect("swiftc unavailable");
        assert!(pdf_status.success(), "PDF reader compilation failed");
        let status = Command::new("swiftc")
            .args([
                "-parse-as-library",
                "-O",
                "-emit-library",
                "-static",
                "-module-name",
                "CaptionAudio",
                "-target",
                &format!("{arch}-apple-macosx13.0"),
                "native/AudioCapture.swift",
                "native/ScreenSnapshots.swift",
                "native/MeetingActivity.swift",
                "native/CalendarEvents.swift",
                "native/WindowPresentation.swift",
                "native/CapturePermissions.swift",
                "-o",
            ])
            .arg(out.join("libCaptionAudio.a"))
            .status()
            .expect("swiftc unavailable");
        assert!(status.success(), "Native audio compilation failed");
        println!("cargo:rustc-link-search=native={}", out.display());
        println!("cargo:rustc-link-search=native=/usr/lib/swift");
        let sdk = Command::new("xcrun")
            .args(["--show-sdk-path"])
            .output()
            .unwrap();
        println!(
            "cargo:rustc-link-search=native={}/usr/lib/swift",
            String::from_utf8_lossy(&sdk.stdout).trim()
        );
        println!("cargo:rustc-link-lib=static=CaptionAudio");
        for framework in [
            "AVFoundation",
            "CoreMedia",
            "ScreenCaptureKit",
            "Foundation",
            "CoreAudio",
            "EventKit",
            "CryptoKit",
            "AudioToolbox",
            "CoreGraphics",
            "Vision",
            "AppKit",
            "ApplicationServices",
            "ImageIO",
            "UniformTypeIdentifiers",
        ] {
            println!("cargo:rustc-link-lib=framework={framework}");
        }
        println!("cargo:rustc-link-arg=-Wl,-rpath,/usr/lib/swift");
    }
    tauri_build::build();
}
