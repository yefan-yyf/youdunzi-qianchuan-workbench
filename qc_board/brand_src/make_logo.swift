import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

let args = CommandLine.arguments
guard args.count >= 4 else { print("usage: make_logo <in.jpg> <out.png> <size>"); exit(1) }
let srcPath = args[1], outPath = args[2]
let outSize = Int(args[3]) ?? 1024

guard let ds = CGImageSourceCreateWithURL(URL(fileURLWithPath: srcPath) as CFURL, nil),
      let img = CGImageSourceCreateImageAtIndex(ds, 0, nil) else {
    print("FAIL load"); exit(1)
}
let w = img.width, h = img.height

let cs = CGColorSpaceCreateDeviceRGB()
var buf = [UInt8](repeating: 255, count: w * h * 4)
guard let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8,
                          bytesPerRow: w * 4, space: cs,
                          bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
    print("FAIL ctx"); exit(1)
}
ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))

func rowStats(_ row: Int) -> (Int, Int, Int) {
    var c = 0, mn = w, mx = -1
    let base = row * w * 4
    for x in 0..<w {
        let i = base + x * 4
        let r = Int(buf[i]), g = Int(buf[i+1]), b = Int(buf[i+2])
        let lum = (r * 299 + g * 587 + b * 114) / 1000
        if lum < 60 {
            c += 1
            if x < mn { mn = x }
            if x > mx { mx = x }
        }
    }
    return (c, mn, mx)
}

func rowIsBlank(_ row: Int) -> Bool {
    let base = row * w * 4
    for x in stride(from: 0, to: w, by: 8) {
        let i = base + x * 4
        let r = Int(buf[i]), g = Int(buf[i+1]), b = Int(buf[i+2])
        if r < 240 || g < 240 || b < 240 { return false }
    }
    return true
}

// CGContext 绘制后缓冲区首行对应图像底部
var topDark = 0
for y in 0..<4 { topDark += rowStats(y).0 }
let flipped = false
func imgY(_ row: Int) -> Int { row }
print("probe topRows dark=\(topDark)")
for r in stride(from: 0, to: h, by: 100) {
    let (c, mn, mx) = rowStats(r)
    print("  row=\(r) imgY=\(h-1-r) dark=\(c) x[\(mn),\(mx)]")
}

// 找文字行：深色像素多且横向跨度大
var textRows: [Int] = []
for r in 0..<h {
    let (c, mn, mx) = rowStats(r)
    if c > 80 && (mx - mn) > 700 && imgY(r) > Int(Double(h) * 0.75) { textRows.append(imgY(r)) }
}
let textTop = textRows.min() ?? h
print("size \(w)x\(h) flipped=\(flipped) textTop=\(textTop) textRows=\(textRows.count)")

// 内容 bbox（非白）
var minX = w, maxX = -1, minY = h, maxY = -1
for r in 0..<h {
    let base = r * w * 4
    let y = imgY(r)
    if y >= textTop { continue }
    for x in stride(from: 0, to: w, by: 2) {
        let i = base + x * 4
        let rr = Int(buf[i]), gg = Int(buf[i+1]), bb = Int(buf[i+2])
        if rr < 240 || gg < 240 || bb < 240 {
            if x < minX { minX = x }
            if x > maxX { maxX = x }
            if y < minY { minY = y }
            if y > maxY { maxY = y }
        }
    }
}
print("content bbox x[\(minX),\(maxX)] y[\(minY),\(maxY)]")

// 裁掉文字
let cropH = max(1, textTop - 34)
guard let cropped = img.cropping(to: CGRect(x: 0, y: 0, width: w, height: cropH)) else {
    print("FAIL crop"); exit(1)
}

// 放到方形白底中央
let scale = Double(outSize) / Double(w)
let drawH = Double(cropH) * scale
let yOff = (Double(outSize) - drawH) / 2.0

guard let outCtx = CGContext(data: nil, width: outSize, height: outSize,
                             bitsPerComponent: 8, bytesPerRow: 0, space: cs,
                             bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
    print("FAIL outctx"); exit(1)
}
outCtx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
outCtx.fill(CGRect(x: 0, y: 0, width: outSize, height: outSize))
outCtx.interpolationQuality = .high
outCtx.draw(cropped, in: CGRect(x: 0, y: yOff, width: Double(outSize), height: drawH))

guard let outImg = outCtx.makeImage() else { print("FAIL image"); exit(1) }
let url = URL(fileURLWithPath: outPath) as CFURL
guard let dest = CGImageDestinationCreateWithURL(url, UTType.png.identifier as CFString, 1, nil) else {
    print("FAIL dest"); exit(1)
}
CGImageDestinationAddImage(dest, outImg, nil)
CGImageDestinationFinalize(dest)
print("OK -> \(outPath) (\(outSize)x\(outSize), content height \(Int(drawH)))")
