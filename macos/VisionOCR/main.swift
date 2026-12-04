import CoreGraphics
import Foundation
import ImageIO
import Vision

struct ObservedBox {
    let text: String
    let confidence: Float
    let minX: CGFloat
    let maxX: CGFloat
    let minY: CGFloat
    let maxY: CGFloat
    var midY: CGFloat { (minY + maxY) * 0.5 }
    var height: CGFloat { max(0.0001, maxY - minY) }
}

struct LineOutput: Codable {
    let text: String
    let confidence: Float
    let bbox: [Double]
}

struct ImageOCRResult: Codable {
    let path: String
    let ok: Bool
    let text: String
    let lines: [LineOutput]
    let error: String?
}

struct BatchOutput: Codable {
    let ok: Bool
    let version: String
    let results: [ImageOCRResult]
}

private func isASCIIWordChar(_ scalar: UnicodeScalar?) -> Bool {
    guard let s = scalar else { return false }
    return (s.value >= 48 && s.value <= 57)
        || (s.value >= 65 && s.value <= 90)
        || (s.value >= 97 && s.value <= 122)
}

private func joinSameLine(_ boxes: [ObservedBox]) -> LineOutput {
    let sorted = boxes.sorted {
        if abs($0.minX - $1.minX) > 0.0005 {
            return $0.minX < $1.minX
        }
        return $0.maxY > $1.maxY
    }
    var combined = ""
    var totalConf: Float = 0.0
    var minX = sorted[0].minX
    var maxX = sorted[0].maxX
    var minY = sorted[0].minY
    var maxY = sorted[0].maxY

    for (idx, box) in sorted.enumerated() {
        let piece = box.text.trimmingCharacters(in: .newlines)
        if idx == 0 {
            combined = piece
        } else if !piece.isEmpty {
            let prev = sorted[idx - 1]
            let gap = box.minX - prev.maxX
            let minH = min(prev.height, box.height)
            let prevLast = combined.unicodeScalars.last
            let nextFirst = piece.unicodeScalars.first
            let needsSpace =
                (isASCIIWordChar(prevLast) && isASCIIWordChar(nextFirst))
                || (gap > max(0.025, 0.9 * minH))
            if needsSpace && !combined.hasSuffix(" ") && !piece.hasPrefix(" ") {
                combined += " "
            }
            combined += piece
        }
        totalConf += box.confidence
        minX = min(minX, box.minX)
        maxX = max(maxX, box.maxX)
        minY = min(minY, box.minY)
        maxY = max(maxY, box.maxY)
    }

    let avgConf = totalConf / Float(max(1, sorted.count))
    let bbox = [
        Double(minX),
        Double(minY),
        Double(max(0.0, maxX - minX)),
        Double(max(0.0, maxY - minY)),
    ]
    return LineOutput(text: combined, confidence: avgConf, bbox: bbox)
}

private func groupAndSortObservations(_ raw: [ObservedBox]) -> [LineOutput] {
    guard !raw.isEmpty else { return [] }

    // Vision normalized coordinates have origin at bottom-left: larger midY = higher on page.
    let topDown = raw.sorted {
        if abs($0.midY - $1.midY) > 0.002 {
            return $0.midY > $1.midY
        }
        return $0.minX < $1.minX
    }

    struct LineCluster {
        var boxes: [ObservedBox]
        var minY: CGFloat
        var maxY: CGFloat
        var sumMidY: CGFloat
        var sumHeight: CGFloat
        var avgMidY: CGFloat { sumMidY / CGFloat(boxes.count) }
        var avgHeight: CGFloat { sumHeight / CGFloat(boxes.count) }
    }

    var clusters: [LineCluster] = []
    for box in topDown {
        var matchedIdx: Int? = nil
        for i in clusters.indices.reversed() {
            let c = clusters[i]
            let minH = max(0.001, min(c.avgHeight, box.height))
            let overlap = min(c.maxY, box.maxY) - max(c.minY, box.minY)
            let centerDiff = abs(c.avgMidY - box.midY)
            if (overlap / minH >= 0.45) || (centerDiff <= 0.45 * minH) {
                matchedIdx = i
                break
            }
            if c.minY - box.maxY > 2.0 * c.avgHeight {
                break
            }
        }

        if let idx = matchedIdx {
            clusters[idx].boxes.append(box)
            clusters[idx].minY = min(clusters[idx].minY, box.minY)
            clusters[idx].maxY = max(clusters[idx].maxY, box.maxY)
            clusters[idx].sumMidY += box.midY
            clusters[idx].sumHeight += box.height
        } else {
            clusters.append(
                LineCluster(
                    boxes: [box],
                    minY: box.minY,
                    maxY: box.maxY,
                    sumMidY: box.midY,
                    sumHeight: box.height
                )
            )
        }
    }

    // Re-sort clusters top-to-bottom by average midY before joining within each line.
    clusters.sort { $0.avgMidY > $1.avgMidY }
    return clusters.map { joinSameLine($0.boxes) }
}

private func recognizeImage(at path: String) -> ImageOCRResult {
    let fm = FileManager.default
    guard fm.fileExists(atPath: path) else {
        return ImageOCRResult(
            path: path,
            ok: false,
            text: "",
            lines: [],
            error: "File does not exist: \(path)"
        )
    }

    let fileURL = URL(fileURLWithPath: path)
    guard let imgSrc = CGImageSourceCreateWithURL(fileURL as CFURL, nil),
          CGImageSourceGetCount(imgSrc) > 0,
          CGImageSourceCreateImageAtIndex(imgSrc, 0, nil) != nil
    else {
        return ImageOCRResult(
            path: path,
            ok: false,
            text: "",
            lines: [],
            error: "Unable to decode image: \(path)"
        )
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
    request.usesLanguageCorrection = true

    let handler = VNImageRequestHandler(url: fileURL, options: [:])
    do {
        try handler.perform([request])
    } catch {
        return ImageOCRResult(
            path: path,
            ok: false,
            text: "",
            lines: [],
            error: "Vision perform failed: \(error.localizedDescription)"
        )
    }

    let observations = request.results ?? []
    var boxes: [ObservedBox] = []
    boxes.reserveCapacity(observations.count)

    for obs in observations {
        guard let top = obs.topCandidates(1).first else { continue }
        let trimmed = top.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { continue }
        let b = obs.boundingBox
        boxes.append(
            ObservedBox(
                text: trimmed,
                confidence: top.confidence,
                minX: b.minX,
                maxX: b.maxX,
                minY: b.minY,
                maxY: b.maxY
            )
        )
    }

    let lines = groupAndSortObservations(boxes)
    let fullText = lines.map(\.text).joined(separator: "\n")
    return ImageOCRResult(path: path, ok: true, text: fullText, lines: lines, error: nil)
}

let VERSION = "0.1.0"
var plainOutput = false
var selfCheck = false
var imagePaths: [String] = []

for arg in CommandLine.arguments.dropFirst() {
    switch arg {
    case "--version", "--self-check":
        selfCheck = true
    case "--plain":
        plainOutput = true
    case "--json":
        plainOutput = false
    case "-h", "--help":
        let usage = """
        Usage: xhs-vision-ocr [--json | --plain | --self-check] <image_path>...
        """
        FileHandle.standardOutput.write(Data((usage + "\n").utf8))
        exit(0)
    default:
        imagePaths.append(arg)
    }
}

if selfCheck {
    let info: [String: Any] = [
        "ok": true,
        "version": VERSION,
        "languages": ["zh-Hans", "zh-Hant", "en-US"],
    ]
    let data = try JSONSerialization.data(withJSONObject: info, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(0)
}

if imagePaths.isEmpty {
    FileHandle.standardError.write(Data("xhs-vision-ocr: at least one image path is required\n".utf8))
    exit(2)
}

var results = Array<ImageOCRResult?>(repeating: nil, count: imagePaths.count)
if imagePaths.count == 1 {
    results[0] = recognizeImage(at: imagePaths[0])
} else {
    let lock = NSLock()
    DispatchQueue.concurrentPerform(iterations: imagePaths.count) { idx in
        let res = recognizeImage(at: imagePaths[idx])
        lock.lock()
        results[idx] = res
        lock.unlock()
    }
}

let unwrapped = results.compactMap { $0 }
let allOk = unwrapped.allSatisfy(\.ok)

if plainOutput {
    for (idx, item) in unwrapped.enumerated() {
        if !item.ok {
            FileHandle.standardError.write(Data("[error] \(item.path): \(item.error ?? "unknown")\n".utf8))
            continue
        }
        if unwrapped.count > 1 {
            if idx > 0 { FileHandle.standardOutput.write(Data("\n".utf8)) }
            FileHandle.standardOutput.write(Data("### \(item.path)\n".utf8))
        }
        FileHandle.standardOutput.write(Data((item.text + "\n").utf8))
    }
    exit(allOk ? 0 : 1)
} else {
    let batch = BatchOutput(ok: allOk, version: VERSION, results: unwrapped)
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.withoutEscapingSlashes]
    let data = try encoder.encode(batch)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
    exit(allOk ? 0 : 1)
}
