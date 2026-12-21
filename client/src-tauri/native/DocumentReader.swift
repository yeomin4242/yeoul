// Isolated local PDF reader. No network, audio, or user settings are accessed.
import AppKit
import Foundation
import PDFKit
import Vision

struct DocumentPage: Codable { let index: Int; let label: String; var text: String; let method: String }
struct PDFImport: Codable {
    var pages: [DocumentPage]; let pageCount: Int; var warnings: [String]
    var characters: Int; var truncated: Bool; var ocrLanguages: [String]
}
struct ReaderFailure: Error { let message: String }

func readPDF(_ url: URL, ocr: Bool) throws -> PDFImport {
    guard let document = PDFDocument(url: url) else { throw ReaderFailure(message: "PDF를 읽지 못했습니다. 파일이 손상되었는지 확인해 주세요.") }
    guard !document.isLocked else { throw ReaderFailure(message: "암호로 잠긴 PDF입니다. 잠금을 해제한 사본을 선택해 주세요.") }
    guard document.pageCount > 0 else { throw ReaderFailure(message: "PDF에 페이지가 없습니다.") }
    let request = VNRecognizeTextRequest(); request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true; request.automaticallyDetectsLanguage = true
    let supported = (try? request.supportedRecognitionLanguages()) ?? ["en-US"]
    let languages = ["ko","en","ru","vi","km","bn"].compactMap { language in supported.first { $0.split(separator: "-").first == Substring(language) } }
    if !languages.isEmpty { request.recognitionLanguages = languages }
    var result = PDFImport(pages: [], pageCount: document.pageCount, warnings: [], characters: 0, truncated: false, ocrLanguages: ocr ? languages : [])
    var ocrPages = 0, emptyPages = 0, ocrFailed = 0
    let count = min(document.pageCount, 300)
    for index in 0..<count {
        if result.characters >= 200_000 { result.truncated = true; break }
        try autoreleasepool {
            guard let page = document.page(at: index) else { throw ReaderFailure(message: "PDF 페이지를 읽지 못했습니다.") }
            var value = page.string ?? "", method = "text"
            if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && ocr && ocrPages < 20 {
                ocrPages += 1; method = "ocr"
                let image = page.thumbnail(of: NSSize(width: 1800, height: 1800), for: .mediaBox)
                var rectangle = CGRect(origin: .zero, size: image.size)
                if let cg = image.cgImage(forProposedRect: &rectangle, context: nil, hints: nil) {
                    do {
                        try VNImageRequestHandler(cgImage: cg, options: [:]).perform([request])
                        value = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
                    } catch { ocrFailed += 1 }
                } else { ocrFailed += 1 }
            }
            // Strip PDF control artifacts which cannot be passed as reference text.
            value = String(String.UnicodeScalarView(value.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) || [9,10,13].contains(Int($0.value)) }))
            value = value.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            let allowance = min(50_000, 200_000 - result.characters)
            if value.unicodeScalars.count > allowance { value = String(value.unicodeScalars.prefix(allowance)); result.truncated = true }
            result.characters += value.unicodeScalars.count
            if value.isEmpty { emptyPages += 1 }
            result.pages.append(DocumentPage(index: index + 1, label: "\(index + 1)쪽", text: value, method: method))
        }
    }
    if result.pages.count < document.pageCount { result.truncated = true }
    if result.truncated { result.warnings.append("추출 한도(300쪽·20만 자·쪽당 5만 자)에 도달했습니다. 표시된 범위만 검색·선택할 수 있습니다.") }
    if emptyPages > 0 { result.warnings.append("\(emptyPages)쪽에서 글자를 읽지 못했습니다. 이미지 쪽은 OCR을 켜고 다시 가져오거나 필요한 내용을 직접 입력해 주세요.") }
    if ocrPages == 20 { result.warnings.append("OCR은 최대 20쪽에 적용합니다. 남은 이미지 쪽은 읽지 못했을 수 있습니다.") }
    if ocrFailed > 0 { result.warnings.append("\(ocrFailed)쪽에서 OCR에 실패했습니다.") }
    if ocrPages == 0 { result.ocrLanguages = [] }
    result.warnings.append("표·다단 문서의 순서와 그림·수식·손글씨는 원본과 다를 수 있습니다. OCR은 macOS가 지원하는 언어만 읽으며 선택 전에 원본을 확인해 주세요.")
    return result
}

@main struct DocumentReader {
    static func main() {
        do {
            let args = CommandLine.arguments
            guard args.count == 3, ["text","ocr"].contains(args[1]) else { throw ReaderFailure(message: "가져오기 요청을 확인해 주세요.") }
            let url = URL(fileURLWithPath: args[2])
            let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
            guard attributes[.type] as? FileAttributeType == .typeRegular,
                  let size = attributes[.size] as? NSNumber, size.int64Value > 0, size.int64Value <= 50 * 1024 * 1024 else { throw ReaderFailure(message: "50MiB 이하의 PDF 파일을 선택해 주세요.") }
            let result = try readPDF(url, ocr: args[1] == "ocr")
            let encoder = JSONEncoder(); encoder.outputFormatting = [.sortedKeys]
            FileHandle.standardOutput.write(try encoder.encode(result))
        } catch {
            let message = (error as? ReaderFailure)?.message ?? "PDF를 읽지 못했습니다. 파일과 읽기 권한을 확인해 주세요."
            let data = try! JSONSerialization.data(withJSONObject: ["error": message], options: [.sortedKeys])
            FileHandle.standardOutput.write(data)
            exit(1)
        }
    }
}
