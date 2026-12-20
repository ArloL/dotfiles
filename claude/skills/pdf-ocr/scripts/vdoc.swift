import Foundation
import Vision
import CoreGraphics
// usage: vdoc file.pdf first last dpi -> JSON lines {"page":n,"text":..., "paragraphs":[...], "tables":[[[cell]]]}
let a = CommandLine.arguments
let doc = CGPDFDocument(URL(fileURLWithPath: a[1]) as CFURL)!
let first = Int(a[2])!, last = Int(a[3])!, dpi = Double(a[4])!
func render(_ page: CGPDFPage) -> CGImage? {
    let s = CGFloat(dpi / 72.0), box = page.getBoxRect(.mediaBox), rot = page.rotationAngle % 360
    var w = Int(box.width * s), h = Int(box.height * s); if rot == 90 || rot == 270 { swap(&w, &h) }
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: s, y: s)
    switch rot { case 90: ctx.translateBy(x: 0, y: box.width); ctx.rotate(by: -.pi/2)
    case 180: ctx.translateBy(x: box.width, y: box.height); ctx.rotate(by: .pi)
    case 270: ctx.translateBy(x: box.height, y: 0); ctx.rotate(by: .pi/2)
    default: break }
    ctx.translateBy(x: -box.minX, y: -box.minY); ctx.drawPDFPage(page); return ctx.makeImage()
}
let sem = DispatchSemaphore(value: 0)
Task {
    for n in first...last {
        guard let page = doc.page(at: n), let img = render(page) else { continue }
        var obj: [String: Any] = ["page": n]
        do {
            let obs = try await RecognizeDocumentsRequest().perform(on: img)
            if let d = obs.first?.document {
                obj["text"] = d.text.transcript
                func bb(_ r: CGRect) -> [Double] { [Double(r.minX), Double(1 - r.maxY), Double(r.width), Double(r.height)] }
                obj["paragraphs"] = d.paragraphs.map { ["t": $0.transcript, "b": bb($0.boundingRegion.boundingBox.cgRect)] as [String: Any] }
                obj["tables"] = d.tables.map { t in ["b": bb(t.boundingRegion.boundingBox.cgRect), "rows": t.rows.map { r in r.map { $0.content.text.transcript } }] as [String: Any] }
            }
        } catch { obj["error"] = "\(error)" }
        print(String(data: try! JSONSerialization.data(withJSONObject: obj), encoding: .utf8)!); fflush(stdout)
    }
    sem.signal()
}
sem.wait()
