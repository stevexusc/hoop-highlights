import AppKit
import Foundation
import Vision

struct Box: Codable {
    let x: Int
    let y: Int
    let w: Int
    let h: Int
    let confidence: Float
}

struct Match: Codable {
    let box: Box
    let distance: Float
    let positiveDistance: Float
    let negativeDistance: Float?
    let featureDistance: Float
    let colorDistance: Float
}

struct MatchOutput: Codable {
    let matches: [Match]
}

enum HelperError: Error, CustomStringConvertible {
    case usage(String)
    case image(String)
    case noFeature(String)

    var description: String {
        switch self {
        case .usage(let message), .image(let message), .noFeature(let message):
            return message
        }
    }
}

func loadImage(_ path: String) throws -> CGImage {
    let url = URL(fileURLWithPath: path)
    guard let image = NSImage(contentsOf: url) else {
        throw HelperError.image("could not load image: \(path)")
    }
    var rect = NSRect(origin: .zero, size: image.size)
    guard let cgImage = image.cgImage(forProposedRect: &rect, context: nil, hints: nil) else {
        throw HelperError.image("could not decode image: \(path)")
    }
    return cgImage
}

func pixelBox(_ observation: VNHumanObservation, width: Int, height: Int) -> Box {
    let normalized = observation.boundingBox
    let padX = normalized.width * 0.08
    let padY = normalized.height * 0.05
    let minX = max(0.0, normalized.minX - padX)
    let maxX = min(1.0, normalized.maxX + padX)
    let minY = max(0.0, normalized.minY - padY)
    let maxY = min(1.0, normalized.maxY + padY)
    let x = Int((minX * Double(width)).rounded())
    let y = Int(((1.0 - maxY) * Double(height)).rounded())
    let w = max(1, Int(((maxX - minX) * Double(width)).rounded()))
    let h = max(1, Int(((maxY - minY) * Double(height)).rounded()))
    return Box(x: x, y: y, w: min(w, width - x), h: min(h, height - y),
               confidence: observation.confidence)
}

func pixelBox(_ normalized: CGRect, confidence: Float, width: Int, height: Int,
              padX: Double = 0.08, padY: Double = 0.05) -> Box {
    let extraX = normalized.width * padX
    let extraY = normalized.height * padY
    let minX = max(0.0, normalized.minX - extraX)
    let maxX = min(1.0, normalized.maxX + extraX)
    let minY = max(0.0, normalized.minY - extraY)
    let maxY = min(1.0, normalized.maxY + extraY)
    let x = Int((minX * Double(width)).rounded())
    let y = Int(((1.0 - maxY) * Double(height)).rounded())
    let w = max(1, Int(((maxX - minX) * Double(width)).rounded()))
    let h = max(1, Int(((maxY - minY) * Double(height)).rounded()))
    return Box(x: x, y: y, w: min(w, width - x), h: min(h, height - y),
               confidence: confidence)
}

func crop(_ image: CGImage, to box: Box) throws -> CGImage {
    let rect = CGRect(x: box.x, y: box.y, width: box.w, height: box.h)
    guard let cropped = image.cropping(to: rect) else {
        throw HelperError.image("could not crop detected player")
    }
    return cropped
}

func colorHistogram(_ image: CGImage) throws -> [Float] {
    let width = 48
    let height = 96
    let bytesPerPixel = 4
    var pixels = [UInt8](repeating: 0, count: width * height * bytesPerPixel)
    guard let context = CGContext(
        data: &pixels, width: width, height: height, bitsPerComponent: 8,
        bytesPerRow: width * bytesPerPixel,
        space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else {
        throw HelperError.image("could not create color-histogram context")
    }
    context.interpolationQuality = .high
    context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
    var histogram = [Float](repeating: 0, count: 64)
    for index in stride(from: 0, to: pixels.count, by: bytesPerPixel) {
        let red = min(3, Int(pixels[index]) / 64)
        let green = min(3, Int(pixels[index + 1]) / 64)
        let blue = min(3, Int(pixels[index + 2]) / 64)
        histogram[red * 16 + green * 4 + blue] += 1
    }
    let total = Float(width * height)
    return histogram.map { $0 / total }
}

func histogramDistance(_ lhs: [Float], _ rhs: [Float]) -> Float {
    zip(lhs, rhs).map { abs($0 - $1) }.reduce(0, +) / 2
}

func featurePrint(_ image: CGImage) throws -> VNFeaturePrintObservation {
    let request = VNGenerateImageFeaturePrintRequest()
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up, options: [:])
    try handler.perform([request])
    guard let observation = request.results?.first as? VNFeaturePrintObservation else {
        throw HelperError.noFeature("Vision did not return an image feature print")
    }
    return observation
}

func intersectionOverUnion(_ lhs: Box, _ rhs: Box) -> Double {
    let x0 = max(lhs.x, rhs.x)
    let y0 = max(lhs.y, rhs.y)
    let x1 = min(lhs.x + lhs.w, rhs.x + rhs.w)
    let y1 = min(lhs.y + lhs.h, rhs.y + rhs.h)
    let intersection = max(0, x1 - x0) * max(0, y1 - y0)
    let union = lhs.w * lhs.h + rhs.w * rhs.h - intersection
    return union > 0 ? Double(intersection) / Double(union) : 0
}

func poseBoxes(_ image: CGImage) throws -> [Box] {
    let request = VNDetectHumanBodyPoseRequest()
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up, options: [:])
    try handler.perform([request])
    var boxes: [Box] = []
    for observation in request.results ?? [] {
        let points = try observation.recognizedPoints(.all).values.filter { $0.confidence >= 0.2 }
        guard points.count >= 4 else { continue }
        let minX = points.map { $0.location.x }.min() ?? 0
        let maxX = points.map { $0.location.x }.max() ?? 0
        let minY = points.map { $0.location.y }.min() ?? 0
        let maxY = points.map { $0.location.y }.max() ?? 0
        let rawW = maxX - minX
        let rawH = maxY - minY
        guard rawW > 0, rawH > 0 else { continue }
        let x0 = max(0.0, minX - rawW * 0.35)
        let x1 = min(1.0, maxX + rawW * 0.35)
        let y0 = max(0.0, minY - rawH * 0.18)
        let y1 = min(1.0, maxY + rawH * 0.18)
        let confidence = points.map { $0.confidence }.reduce(0, +) / Float(points.count)
        boxes.append(Box(
            x: Int((x0 * Double(image.width)).rounded()),
            y: Int(((1.0 - y1) * Double(image.height)).rounded()),
            w: max(1, Int(((x1 - x0) * Double(image.width)).rounded())),
            h: max(1, Int(((y1 - y0) * Double(image.height)).rounded())),
            confidence: confidence
        ))
    }
    return boxes
}

func salientBoxes(_ image: CGImage) throws -> [Box] {
    let request = VNGenerateObjectnessBasedSaliencyImageRequest()
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up, options: [:])
    try handler.perform([request])
    guard let observation = request.results?.first as? VNSaliencyImageObservation else {
        return []
    }
    return (observation.salientObjects ?? []).compactMap { object in
        let box = pixelBox(object.boundingBox, confidence: object.confidence,
                           width: image.width, height: image.height,
                           padX: 0.12, padY: 0.12)
        let widthRatio = Double(box.w) / Double(image.width)
        let heightRatio = Double(box.h) / Double(image.height)
        guard widthRatio <= 0.2, heightRatio >= 0.06, heightRatio <= 0.55 else { return nil }
        return box
    }
}

func detectPeople(_ image: CGImage) throws -> [Box] {
    let request = VNDetectHumanRectanglesRequest()
    // Court players are frequently occluded below the waist; upper-body mode is far
    // more useful than requiring a completely visible standing person.
    request.upperBodyOnly = true
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up, options: [:])
    try handler.perform([request])
    var boxes = (request.results ?? []).map {
        let upper = pixelBox($0, width: image.width, height: image.height)
        let extraX = Int((Double(upper.w) * 0.35).rounded())
        let extraTop = Int((Double(upper.h) * 0.10).rounded())
        let x = max(0, upper.x - extraX)
        let y = max(0, upper.y - extraTop)
        let w = min(image.width - x, upper.w + extraX * 2)
        let h = min(image.height - y, Int((Double(upper.h) * 2.2).rounded()))
        return Box(x: x, y: y, w: w, h: h, confidence: upper.confidence)
    }
    for box in try poseBoxes(image) where !boxes.contains(where: { intersectionOverUnion($0, box) >= 0.35 }) {
        boxes.append(box)
    }
    for box in try salientBoxes(image) where !boxes.contains(where: { intersectionOverUnion($0, box) >= 0.35 }) {
        boxes.append(box)
    }
    return boxes
}

func gridBoxes(_ image: CGImage, around detected: [Box]) -> [Box] {
    guard !detected.isEmpty else { return [] }
    let sortedY = detected.map { $0.y }.sorted()
    let sortedH = detected.map { $0.h }.sorted()
    let medianY = sortedY[sortedY.count / 2]
    let medianH = sortedH[sortedH.count / 2]
    var boxes: [Box] = []
    for scale in [0.78, 0.95, 1.12] {
        let h = max(100, min(Int(Double(medianH) * scale), image.height / 2))
        let w = max(44, Int(Double(h) * 0.42))
        let step = max(22, w / 2)
        for yShift in [-12, 10] {
            let y = max(0, min(image.height - h, medianY + yShift))
            var x = 0
            while x + w <= image.width {
                let box = Box(x: x, y: y, w: w, h: h, confidence: 0.45)
                if !detected.contains(where: { intersectionOverUnion($0, box) >= 0.7 }) {
                    boxes.append(box)
                }
                x += step
            }
        }
    }
    return boxes
}

func colorOnlyDistance(_ candidate: [Float], references: [[Float]]) -> Float {
    let distances = references.map { histogramDistance(candidate, $0) }.sorted()
    let keep = min(2, distances.count)
    return distances.prefix(keep).reduce(0, +) / Float(keep)
}

func appearanceDistances(candidate: CGImage, referenceImages: [CGImage],
                         referenceFeatures: [VNFeaturePrintObservation],
                         referenceColors: [[Float]]) throws -> (Float, Float, Float) {
    let candidateFeature = try featurePrint(candidate)
    let candidateColor = try colorHistogram(candidate)
    var distances: [(Float, Float, Float)] = []
    for index in referenceFeatures.indices {
        var feature: Float = 0
        try candidateFeature.computeDistance(&feature, to: referenceFeatures[index])
        let color = histogramDistance(candidateColor, referenceColors[index])
        let combined = 0.5 * min(1, feature / 2) + 0.5 * color
        distances.append((combined, feature, color))
    }
    distances.sort { $0.0 < $1.0 }
    let keep = min(2, distances.count)
    let selected = distances.prefix(keep)
    return (
        selected.map { $0.0 }.reduce(0, +) / Float(keep),
        selected.map { $0.1 }.reduce(0, +) / Float(keep),
        selected.map { $0.2 }.reduce(0, +) / Float(keep)
    )
}

func match(framePath: String, referencePaths: [String], negativePaths: [String]) throws -> MatchOutput {
    guard !referencePaths.isEmpty else {
        throw HelperError.usage("match requires at least one reference crop")
    }
    let referenceImages = try referencePaths.map { try loadImage($0) }
    let referenceFeatures = try referenceImages.map { try featurePrint($0) }
    let referenceColors = try referenceImages.map { try colorHistogram($0) }
    let negativeImages = try negativePaths.map { try loadImage($0) }
    let negativeFeatures = try negativeImages.map { try featurePrint($0) }
    let negativeColors = try negativeImages.map { try colorHistogram($0) }
    let frame = try loadImage(framePath)
    var matches: [Match] = []
    let detected = try detectPeople(frame).filter { $0.w <= Int(Double($0.h) * 1.2) }
    let rankedGrid = try gridBoxes(frame, around: detected).map { box -> (Float, Box) in
        let colors = try colorHistogram(crop(frame, to: box))
        let positive = colorOnlyDistance(colors, references: referenceColors)
        let negative = negativeColors.isEmpty ? 0 : colorOnlyDistance(colors, references: negativeColors)
        return (positive - 0.65 * negative, box)
    }.sorted { $0.0 < $1.0 }
    let boxes = detected + rankedGrid.prefix(24).map { $0.1 }
    for box in boxes {
        let candidateImage = try crop(frame, to: box)
        let positive = try appearanceDistances(
            candidate: candidateImage, referenceImages: referenceImages,
            referenceFeatures: referenceFeatures, referenceColors: referenceColors
        )
        var negativeDistance: Float? = nil
        if !negativeImages.isEmpty {
            negativeDistance = try appearanceDistances(
                candidate: candidateImage, referenceImages: negativeImages,
                referenceFeatures: negativeFeatures, referenceColors: negativeColors
            ).0
        }
        // A correction supplies the previous wrong choice as a hard negative. Ranking by
        // positive distance minus negative distance makes that feedback immediately useful.
        let score = positive.0 - 0.65 * (negativeDistance ?? 0)
        matches.append(Match(box: box, distance: score,
                             positiveDistance: positive.0,
                             negativeDistance: negativeDistance,
                             featureDistance: positive.1, colorDistance: positive.2))
    }
    matches.sort { $0.distance < $1.distance }
    return MatchOutput(matches: matches)
}

do {
    let arguments = Array(CommandLine.arguments.dropFirst())
    guard arguments.count >= 3, arguments[0] == "match" else {
        throw HelperError.usage(
            "usage: macos_vision_player match FRAME REFERENCE_CROP [...] " +
            "[--negative HARD_NEGATIVE_CROP ...]"
        )
    }
    let paths = Array(arguments.dropFirst(2))
    let split = paths.firstIndex(of: "--negative")
    let referencePaths = split.map { Array(paths[..<$0]) } ?? paths
    let negativePaths = split.map { Array(paths[paths.index(after: $0)...]) } ?? []
    let output = try match(framePath: arguments[1], referencePaths: referencePaths,
                           negativePaths: negativePaths)
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    FileHandle.standardOutput.write(try encoder.encode(output))
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch {
    FileHandle.standardError.write(Data("error: \(error)\n".utf8))
    exit(2)
}
