import Cocoa
// drive <bundle-id> <cmd> args…   Refuses to send input unless that app is frontmost.
func die(_ s:String)->Never{FileHandle.standardError.write((s+"\n").data(using:.utf8)!);exit(2)}
let a=Array(CommandLine.arguments.dropFirst())
if a.first=="perms"{print("accessibility",AXIsProcessTrusted(),"screen",CGPreflightScreenCaptureAccess());exit(0)}
guard a.count>=2 else{die("usage")}
let id=a[0],cmd=a[1],r=Array(a.dropFirst(2))
func windows()->[[String:Any]]{
  let pids=NSRunningApplication.runningApplications(withBundleIdentifier:id).map{Int($0.processIdentifier)}
  let l=CGWindowListCopyWindowInfo([.optionOnScreenOnly,.excludeDesktopElements],kCGNullWindowID) as! [[String:Any]]
  return l.filter{pids.contains($0[kCGWindowOwnerPID as String] as! Int)}
}
if cmd=="windows"{for x in windows(){print(x[kCGWindowNumber as String]!,x[kCGWindowLayer as String]!,x[kCGWindowName as String] ?? "",(x[kCGWindowBounds as String] as! [String:Any]).sorted{$0.key<$1.key}.map{"\($0.key)=\($0.value)"}.joined(separator:" "))};exit(0)}
func front(){if id=="any"{return};guard NSWorkspace.shared.frontmostApplication?.bundleIdentifier==id else{die("REFUSED: front is \(NSWorkspace.shared.frontmostApplication?.bundleIdentifier ?? "none")")}}
let src=CGEventSource(stateID:.hidSystemState)
func fl(_ s:String)->CGEventFlags{var f:CGEventFlags=[];for c in s{switch c{case "c":f.insert(.maskCommand);case "s":f.insert(.maskShift);case "o":f.insert(.maskAlternate);case "t":f.insert(.maskControl);default:break}};return f}
func post(_ e:CGEvent){front();e.post(tap:.cghidEventTap);usleep(25000)}
func key(_ k:CGKeyCode,_ f:CGEventFlags){for d in [true,false]{let e=CGEvent(keyboardEventSource:src,virtualKey:k,keyDown:d)!;e.flags=f;post(e)}}
func mouse(_ t:CGEventType,_ p:CGPoint,_ b:CGMouseButton = .left,_ f:CGEventFlags=[],_ n:Int64=1){let e=CGEvent(mouseEventSource:src,mouseType:t,mouseCursorPosition:p,mouseButton:b)!;e.flags=f;e.setIntegerValueField(.mouseEventClickState,value:n);post(e)}
func pt(_ i:Int)->CGPoint{CGPoint(x:Double(r[i])!,y:Double(r[i+1])!)}
func ax(_ e:AXUIElement,_ k:String)->AnyObject?{var v:AnyObject?;return AXUIElementCopyAttributeValue(e,k as CFString,&v) == .success ? v:nil}
func kids(_ e:AXUIElement)->[AXUIElement]{ax(e,"AXChildren") as? [AXUIElement] ?? []}
func app()->AXUIElement{guard let p=NSRunningApplication.runningApplications(withBundleIdentifier:id).first else{die("not running")};let e=AXUIElementCreateApplication(p.processIdentifier);AXUIElementSetMessagingTimeout(e,3);return e}
if cmd=="menus"{ // title, enabled, shortcut
  func walk(_ e:AXUIElement,_ d:Int){for c in kids(e){let role=ax(c,"AXRole") as? String ?? "";if role=="AXMenu"{walk(c,d);continue}
    let t=ax(c,"AXTitle") as? String ?? "";let en=(ax(c,"AXEnabled") as? Bool) ?? true;let ch=ax(c,"AXMenuItemCmdChar") as? String ?? "";let m=ax(c,"AXMenuItemCmdModifiers") as? Int ?? 0
    let mod=(m&4 != 0 ? "⌃":"")+(m&2 != 0 ? "⌥":"")+(m&1 != 0 ? "⇧":"")+(m&8 != 0 ? "":"⌘")
    print(String(repeating:"  ",count:d)+(t.isEmpty ? "—":t)+(en ? "":" [dim]")+(ch.isEmpty ? "":"  "+mod+ch));if d<2{walk(c,d+1)}}}
  guard let b=ax(app(),"AXMenuBar") else{die("no menu bar")};walk(b as! AXUIElement,0);exit(0)}
if cmd=="tree"{ // focused window's controls
  let a=app();let max=r.isEmpty ? 6:Int(r[0])!;var n=0
  func walk(_ e:AXUIElement,_ d:Int){n+=1;if n>400{return};var f="";if let v=ax(e,"AXFrame"){var q=CGRect.zero;AXValueGetValue(v as! AXValue,.cgRect,&q);f="\(Int(q.minX)),\(Int(q.minY)) \(Int(q.width))x\(Int(q.height))"}
    let l=["AXTitle","AXDescription","AXValue"].compactMap{ax(e,$0) as? String}.filter{!$0.isEmpty}.map{String($0.prefix(50)).replacingOccurrences(of:"\n",with:"⏎")}.joined(separator:" | ")
    let s=(ax(e,"AXSelected") as? Bool)==true ? " SEL":"";let k=(ax(e,"AXFocused") as? Bool)==true ? " FOCUS":""
    print(String(repeating:" ",count:d)+(ax(e,"AXRole") as? String ?? "?")+" "+l+" ["+f+"]"+s+k);if d<max{for c in kids(e){walk(c,d+1)}}}
  for w in (ax(a,"AXWindows") as? [AXUIElement] ?? []){walk(w,0)};exit(0)}
front()
switch cmd{
case "key": key(CGKeyCode(r[0])!,fl(r.count>1 ? r[1]:""))           // key <code> [csot]
case "type": for c in r[0].utf16{for d in [true,false]{let e=CGEvent(keyboardEventSource:src,virtualKey:0,keyDown:d)!;e.flags=[];var u=c;e.keyboardSetUnicodeString(stringLength:1,unicodeString:&u);post(e)}}
case "click": let f=fl(r.count>2 ? r[2]:"");mouse(.mouseMoved,pt(0));mouse(.leftMouseDown,pt(0),.left,f);mouse(.leftMouseUp,pt(0),.left,f)
case "double": for n in [1,2]{mouse(.leftMouseDown,pt(0),.left,[],Int64(n));mouse(.leftMouseUp,pt(0),.left,[],Int64(n))}
case "right": mouse(.mouseMoved,pt(0));mouse(.rightMouseDown,pt(0),.right);mouse(.rightMouseUp,pt(0),.right)
case "drag": let p=pt(0),q=pt(2);mouse(.mouseMoved,p);mouse(.leftMouseDown,p);usleep(200000);for i in 1...20{let t=Double(i)/20;mouse(.leftMouseDragged,CGPoint(x:p.x+(q.x-p.x)*t,y:p.y+(q.y-p.y)*t))};usleep(300000);mouse(.leftMouseUp,q)
case "move": mouse(.mouseMoved,pt(0));usleep(30000);mouse(.mouseMoved,CGPoint(x:pt(0).x+1,y:pt(0).y))
case "scroll": let e=CGEvent(scrollWheelEvent2Source:src,units:.pixel,wheelCount:2,wheel1:Int32(r[2])!,wheel2:Int32(r[3])!,wheel3:0)!;mouse(.mouseMoved,pt(0));e.location=pt(0);post(e)
case "slow": // slow x y x y flags shot : drags in 60 steps, photographs before the drop
  let p=pt(0),q=pt(2),f=fl(r.count>4 ? r[4]:"");mouse(.mouseMoved,p);usleep(100000);mouse(.leftMouseDown,p,.left,f);usleep(300000)
  for i in 1...60{let t=Double(i)/60;mouse(.leftMouseDragged,CGPoint(x:p.x+(q.x-p.x)*t,y:p.y+(q.y-p.y)*t),.left,f)}
  usleep(700000);if r.count>5{let t=Process();t.launchPath="/usr/sbin/screencapture";t.arguments=["-x","-C","/tmp/\(r[5]).png"];t.launch();t.waitUntilExit()}
  mouse(.leftMouseUp,q,.left,f)
default: die("unknown \(cmd)")}
