import Foundation
import Vision
import CoreGraphics
import ImageIO
// usage: vocr file.pdf [firstPage lastPage]  -> JSON lines {"page":n,"lines":[[text,x,y,w,h,conf],...]} (x,y top-left origin, 0..1)
let args = CommandLine.arguments
guard let doc = CGPDFDocument(URL(fileURLWithPath: args[1]) as CFURL) else { fputs("cannot open\n", stderr); exit(1) }
let first = args.count > 2 ? Int(args[2])! : 1
let last = args.count > 3 ? Int(args[3])! : doc.numberOfPages
let scale: CGFloat = CGFloat(Double(ProcessInfo.processInfo.environment["DPI"] ?? "300")! / 72.0)
for n in first...last {
    guard let page = doc.page(at: n) else { continue }
    let box = page.getBoxRect(.mediaBox)
    let rot = page.rotationAngle % 360
    var w = Int(box.width * scale), h = Int(box.height * scale)
    if rot == 90 || rot == 270 { swap(&w, &h) }
    let cs = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: cs, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { continue }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: scale, y: scale)
    switch rot {
    case 90: ctx.translateBy(x: 0, y: box.width); ctx.rotate(by: -.pi / 2)
    case 180: ctx.translateBy(x: box.width, y: box.height); ctx.rotate(by: .pi)
    case 270: ctx.translateBy(x: box.height, y: 0); ctx.rotate(by: .pi / 2)
    default: break
    }
    ctx.translateBy(x: -box.minX, y: -box.minY)
    ctx.drawPDFPage(page)
    guard let img = ctx.makeImage() else { continue }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = ["en-US"]
    try? VNImageRequestHandler(cgImage: img, options: [:]).perform([req])
    var lines: [[Any]] = []
    for o in req.results ?? [] {
        guard let c = o.topCandidates(1).first else { continue }
        let b = o.boundingBox
        lines.append([c.string, Double(b.minX), Double(1 - b.maxY), Double(b.width), Double(b.height), Double(c.confidence)])
    }
    let obj: [String: Any] = ["page": n, "lines": lines]
    let data = try! JSONSerialization.data(withJSONObject: obj)
    print(String(data: data, encoding: .utf8)!)
    fflush(stdout)
}
