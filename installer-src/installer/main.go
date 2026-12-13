// 实时语音转中文字幕 v1.3.7 图形安装程序（纯 Win32，无控制台窗口）
//
// v1.2 修安装器「未响应」：
//  1. main 线程 runtime.LockOSThread()：窗口由创建它的 OS 线程拥有，
//     Go 调度迁移主 goroutine 会让消息队列无人处理，窗口被系统标记未响应。
//  2. 解压在后台 goroutine，UI 更新一律 PostMessage 自定义消息回 UI 线程
//     处理，worker 线程绝不直接 SendMessage/SetWindowText 改控件。
//  3. 进度按字节计算、每 200ms 最多更新一次，状态含已用时间与当前文件，
//     杀毒软件逐文件扫描导致慢时界面仍有反馈。
//  4. 安装前检测关键文件被占用（旧版软件未关）：弹窗提示关闭后重试/取消；
//     解压中单个文件被占用则跳过并记录，装完汇总提示，不再卡死。
package main

import (
	"archive/zip"
	"bytes"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
	"unsafe"
)

//go:embed payload.zip
var payload []byte

var (
	user32   = syscall.NewLazyDLL("user32.dll")
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	advapi32 = syscall.NewLazyDLL("advapi32.dll")
	comctl32 = syscall.NewLazyDLL("comctl32.dll")

	procRegisterClassExW  = user32.NewProc("RegisterClassExW")
	procCreateWindowExW   = user32.NewProc("CreateWindowExW")
	procDefWindowProcW    = user32.NewProc("DefWindowProcW")
	procGetMessageW       = user32.NewProc("GetMessageW")
	procTranslateMessage  = user32.NewProc("TranslateMessage")
	procDispatchMessageW  = user32.NewProc("DispatchMessageW")
	procPostQuitMessage   = user32.NewProc("PostQuitMessage")
	procPostMessageW      = user32.NewProc("PostMessageW")
	procSendMessageW      = user32.NewProc("SendMessageW")
	procSetWindowTextW    = user32.NewProc("SetWindowTextW")
	procGetWindowTextW    = user32.NewProc("GetWindowTextW")
	procMessageBoxW       = user32.NewProc("MessageBoxW")
	procEnableWindow      = user32.NewProc("EnableWindow")
	procLoadIconW         = user32.NewProc("LoadIconW")
	procLoadCursorW       = user32.NewProc("LoadCursorW")
	procGetModuleHandleW  = kernel32.NewProc("GetModuleHandleW")
	procInitCommonCtrlsEx = comctl32.NewProc("InitCommonControlsEx")
	procCreateSnapshot    = kernel32.NewProc("CreateToolhelp32Snapshot")
	procProcessFirstW     = kernel32.NewProc("Process32FirstW")
	procProcessNextW      = kernel32.NewProc("Process32NextW")
	procOpenProcess       = kernel32.NewProc("OpenProcess")
	procTerminateProcess  = kernel32.NewProc("TerminateProcess")
	procCloseHandle       = kernel32.NewProc("CloseHandle")
	procQueryFullImage    = kernel32.NewProc("QueryFullProcessImageNameW")
)

const appVersion = "1.3.7"
const appUserModelID = "Vencent.RealtimeSubtitle.App.1" // 须与 app/main.py 一致 // 单一版本源，须与 app/version.py / VERSION.txt 一致

const (
	WS_OVERLAPPEDWINDOW = 0x00CF0000
	WS_VISIBLE          = 0x10000000
	WS_CHILD            = 0x40000000
	WS_BORDER           = 0x00800000
	WS_TABSTOP          = 0x00010000
	ES_AUTOHSCROLL      = 0x00000080
	BS_PUSHBUTTON       = 0x00000000
	BS_AUTOCHECKBOX     = 0x00000003
	SS_LEFT             = 0x00000000
	WM_DESTROY          = 0x0002
	WM_CLOSE            = 0x0010
	WM_COMMAND          = 0x0111
	WM_APP              = 0x8000
	WM_INSTALL_PROGRESS = WM_APP + 1 // wParam=百分比，状态文本读全局原子变量
	WM_INSTALL_DONE     = WM_APP + 2
	WM_INSTALL_FAIL     = WM_APP + 3
	PBM_SETRANGE32      = 0x0406
	PBM_SETPOS          = 0x0402
	BM_GETCHECK         = 0x00F0
	BM_SETCHECK         = 0x00F1
	BST_CHECKED         = 1
	IDC_INSTALL         = 101
	IDC_PATH            = 102
	IDC_SHORTCUT        = 103
	IDC_PROGRESS        = 104
	IDC_STATUS          = 105
	MB_OK               = 0x0
	MB_OKCANCEL         = 0x1
	MB_RETRYCANCEL      = 0x5
	MB_YESNOCANCEL      = 0x3
	MB_ICONERROR        = 0x10
	MB_ICONQUESTION     = 0x20
	MB_ICONINFO         = 0x40
	IDOK                = 1
	IDRETRY             = 4
	IDYES               = 6
	IDNO                = 7
)

type WNDCLASSEX struct {
	Size       uint32
	Style      uint32
	WndProc    uintptr
	ClsExtra   int32
	WndExtra   int32
	Instance   uintptr
	Icon       uintptr
	Cursor     uintptr
	Background uintptr
	MenuName   *uint16
	ClassName  *uint16
	IconSm     uintptr
}

type MSG struct {
	Hwnd    uintptr
	Message uint32
	WParam  uintptr
	LParam  uintptr
	Time    uint32
	Pt      struct{ X, Y int32 }
}

var (
	hwndMain, hwndPath, hwndBtn, hwndCheck, hwndProg, hwndStatus uintptr
	installing                                                   atomic.Bool
	finished                                                     atomic.Bool // 已完成/失败，按钮变「关闭」
	statusText                                                   atomic.Value // string，worker 写、UI 线程读
	resultText                                                   atomic.Value // string，完成/失败说明
)

func utf16(s string) *uint16 {
	p, _ := syscall.UTF16PtrFromString(s)
	return p
}

// 以下 UI 函数只允许在 UI 线程调用。
func createControl(class, text string, style uintptr, x, y, w, h, id int) uintptr {
	hwnd, _, _ := procCreateWindowExW.Call(0, uintptr(unsafe.Pointer(utf16(class))),
		uintptr(unsafe.Pointer(utf16(text))), style,
		uintptr(x), uintptr(y), uintptr(w), uintptr(h),
		hwndMain, uintptr(id), 0, 0)
	return hwnd
}

func setText(hwnd uintptr, s string) {
	procSetWindowTextW.Call(hwnd, uintptr(unsafe.Pointer(utf16(s))))
}

func msgBox(text, title string, flags uintptr) uintptr {
	r, _, _ := procMessageBoxW.Call(hwndMain, uintptr(unsafe.Pointer(utf16(text))),
		uintptr(unsafe.Pointer(utf16(title))), flags)
	return r
}

func wndProc(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	switch msg {
	case WM_COMMAND:
		if int(wParam&0xFFFF) == IDC_INSTALL {
			if finished.Load() {
				procPostQuitMessage.Call(0) // 「关闭」按钮：干净退出
			} else if !installing.Load() {
				startInstall()
			}
		}
		return 0
	case WM_INSTALL_PROGRESS:
		procSendMessageW.Call(hwndProg, PBM_SETPOS, wParam, 0)
		if s, ok := statusText.Load().(string); ok {
			setText(hwndStatus, s)
		}
		return 0
	case WM_INSTALL_DONE:
		installing.Store(false)
		finished.Store(true)
		procSendMessageW.Call(hwndProg, PBM_SETPOS, 100, 0)
		setText(hwndStatus, "安装完成！点「关闭」退出安装程序。")
		setText(hwndBtn, "关闭")
		procEnableWindow.Call(hwndBtn, 1)
		if s, ok := resultText.Load().(string); ok && s != "" {
			msgBox(s, "安装完成", MB_OK|MB_ICONINFO)
		}
		return 0
	case WM_INSTALL_FAIL:
		installing.Store(false)
		finished.Store(true)
		setText(hwndStatus, "安装出错，点「关闭」退出，或关掉窗口重试。")
		setText(hwndBtn, "关闭")
		procEnableWindow.Call(hwndBtn, 1)
		if s, ok := resultText.Load().(string); ok {
			msgBox(s, "错误", MB_OK|MB_ICONERROR)
		}
		return 0
	case WM_CLOSE:
		if !installing.Load() {
			procPostQuitMessage.Call(0)
			return 0
		}
		if installing.Load() {
			if msgBox("正在安装，确定要退出吗？已解压的文件会保留，可重新运行安装器覆盖。",
				"确认退出", MB_OKCANCEL|MB_ICONQUESTION) != IDOK {
				return 0
			}
		}
		procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
		return 0
	case WM_DESTROY:
		procPostQuitMessage.Call(0)
		return 0
	}
	r, _, _ := procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
	return r
}

func main() {
	runtime.LockOSThread() // 窗口消息队列归创建线程所有，禁止 Go 迁移主 goroutine
	var icc struct {
		Size uint32
		ICC  uint32
	}
	icc.Size = uint32(unsafe.Sizeof(icc))
	icc.ICC = 0x20 // ICC_PROGRESS_CLASS
	procInitCommonCtrlsEx.Call(uintptr(unsafe.Pointer(&icc)))

	hInst, _, _ := procGetModuleHandleW.Call(0)
	icon, _, _ := procLoadIconW.Call(hInst, 1)
	cursor, _, _ := procLoadCursorW.Call(0, 32512)
	className := utf16("RealtimeSubtitleSetup")
	wc := WNDCLASSEX{
		Size:       uint32(unsafe.Sizeof(WNDCLASSEX{})),
		WndProc:    syscall.NewCallback(wndProc),
		Instance:   hInst,
		Icon:       icon,
		Cursor:     cursor,
		Background: 6,
		ClassName:  className,
		IconSm:     icon,
	}
	procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))

	hwndMain, _, _ = procCreateWindowExW.Call(0,
		uintptr(unsafe.Pointer(className)),
		uintptr(unsafe.Pointer(utf16("实时语音转中文字幕 v"+appVersion+" 安装程序"))),
		WS_OVERLAPPEDWINDOW|WS_VISIBLE,
		300, 200, 560, 330, 0, 0, hInst, 0)

	createControl("STATIC", "实时语音转中文字幕 v"+appVersion, WS_CHILD|WS_VISIBLE|SS_LEFT, 24, 18, 500, 24, 0)
	createControl("STATIC", "英语 / 日语 / 韩语 / 俄语语音实时转中文字幕，支持 Ollama 本机模型。",
		WS_CHILD|WS_VISIBLE|SS_LEFT, 24, 46, 500, 20, 0)
	createControl("STATIC", "安装位置：", WS_CHILD|WS_VISIBLE|SS_LEFT, 24, 84, 500, 20, 0)
	home, _ := os.UserHomeDir()
	def := filepath.Join(home, "RealtimeSubtitle")
	hwndPath = createControl("EDIT", def,
		WS_CHILD|WS_VISIBLE|WS_BORDER|WS_TABSTOP|ES_AUTOHSCROLL, 24, 108, 496, 26, IDC_PATH)
	hwndCheck = createControl("BUTTON", "创建桌面和开始菜单快捷方式",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_AUTOCHECKBOX, 24, 146, 300, 22, IDC_SHORTCUT)
	procSendMessageW.Call(hwndCheck, BM_SETCHECK, BST_CHECKED, 0)
	hwndProg = createControl("msctls_progress32", "",
		WS_CHILD|WS_VISIBLE, 24, 182, 496, 20, IDC_PROGRESS)
	procSendMessageW.Call(hwndProg, PBM_SETRANGE32, 0, 100)
	hwndStatus = createControl("STATIC", "点「安装」开始。模型文件首次运行时在软件里下载。",
		WS_CHILD|WS_VISIBLE|SS_LEFT, 24, 212, 496, 40, IDC_STATUS)
	hwndBtn = createControl("BUTTON", "安装",
		WS_CHILD|WS_VISIBLE|WS_TABSTOP|BS_PUSHBUTTON, 400, 244, 120, 34, IDC_INSTALL)

	var msg MSG
	for {
		r, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(r) <= 0 {
			break
		}
		procTranslateMessage.Call(uintptr(unsafe.Pointer(&msg)))
		procDispatchMessageW.Call(uintptr(unsafe.Pointer(&msg)))
	}
}

// startInstall 在 UI 线程读控件、做占用预检，再把解压交给后台 goroutine。
func startInstall() {
	buf := make([]uint16, 1024)
	n, _, _ := procGetWindowTextW.Call(hwndPath, uintptr(unsafe.Pointer(&buf[0])), 1024)
	dest := strings.TrimSpace(syscall.UTF16ToString(buf[:n]))
	if dest == "" {
		home, _ := os.UserHomeDir()
		dest = filepath.Join(home, "RealtimeSubtitle")
	}
	parent := filepath.Dir(dest)
	if filepath.Base(dest) != "RealtimeSubtitle" {
		parent = dest
		dest = filepath.Join(dest, "RealtimeSubtitle")
	}
	check, _, _ := procSendMessageW.Call(hwndCheck, BM_GETCHECK, 0, 0)

	// v1.2.2 占用/进程预检：旧版运行中会锁文件，旧版曾静默跳过覆盖
	// 导致装了 v1.2 打开仍是 v1.1。现在检测进程并提供自动关闭。
	for {
		procs := runningAppProcesses(dest)
		locked := lockedKeyFiles(dest)
		if len(procs) == 0 && len(locked) == 0 {
			break
		}
		r := msgBox("检测到旧版「实时语音转中文字幕」正在运行或文件被占用，"+
			"不关闭就无法覆盖升级（会出现装了新版打开还是旧版）。\n\n"+
			"点「是」：自动关闭旧版并继续安装 v"+appVersion+"\n"+
			"点「否」：我自己关好后再检测\n点「取消」：退出安装",
			"旧版正在运行", MB_YESNOCANCEL|MB_ICONQUESTION)
		if r == IDYES {
			killProcesses(procs)
			time.Sleep(800 * time.Millisecond)
			continue
		}
		if r != IDNO {
			return
		}
	}
	installing.Store(true)
	procEnableWindow.Call(hwndBtn, 0)
	procSendMessageW.Call(hwndProg, PBM_SETPOS, 0, 0)
	setText(hwndStatus, "正在安装…")
	go doInstall(parent, dest, check == BST_CHECKED)
}


// runningAppProcesses 返回可执行文件位于安装目录内的进程 PID
// （启动器 exe 与 python\\pythonw.exe），用于升级前自动关闭旧版。
func runningAppProcesses(dest string) []uint32 {
	snap, _, _ := procCreateSnapshot.Call(0x2, 0) // TH32CS_SNAPPROCESS
	if snap == ^uintptr(0) || snap == 0 {
		return nil
	}
	defer procCloseHandle.Call(snap)
	type processEntry struct {
		Size uint32; Usage uint32; PID uint32; _ uintptr
		ModuleID uint32; Threads uint32; ParentPID uint32
		PriClass int32; Flags uint32; ExeFile [260]uint16
	}
	var e processEntry
	e.Size = uint32(unsafe.Sizeof(e))
	r, _, _ := procProcessFirstW.Call(snap, uintptr(unsafe.Pointer(&e)))
	var pids []uint32
	for r != 0 {
		name := strings.ToLower(syscall.UTF16ToString(e.ExeFile[:]))
		if name == "实时语音转中文字幕.exe" || name == "pythonw.exe" || name == "python.exe" {
			if path := processImagePath(e.PID); path != "" &&
				strings.HasPrefix(strings.ToLower(path), strings.ToLower(dest)+`\`) {
				pids = append(pids, e.PID)
			}
		}
		r, _, _ = procProcessNextW.Call(snap, uintptr(unsafe.Pointer(&e)))
	}
	return pids
}

func processImagePath(pid uint32) string {
	h, _, _ := procOpenProcess.Call(0x1000, 0, uintptr(pid)) // QUERY_LIMITED_INFORMATION
	if h == 0 {
		return ""
	}
	defer procCloseHandle.Call(h)
	buf := make([]uint16, 1024)
	size := uint32(len(buf))
	r, _, _ := procQueryFullImage.Call(h, 0, uintptr(unsafe.Pointer(&buf[0])),
		uintptr(unsafe.Pointer(&size)))
	if r == 0 {
		return ""
	}
	return syscall.UTF16ToString(buf[:size])
}

func killProcesses(pids []uint32) {
	for _, pid := range pids {
		h, _, _ := procOpenProcess.Call(0x0001, 0, uintptr(pid)) // TERMINATE
		if h != 0 {
			procTerminateProcess.Call(h, 0)
			procCloseHandle.Call(h)
		}
	}
}

// lockedKeyFiles 试探关键文件能否以写方式打开（不存在视为未占用）。
func lockedKeyFiles(dest string) []string {
	keys := []string{"实时语音转中文字幕.exe", "卸载.exe",
		filepath.Join("python", "pythonw.exe"),
		filepath.Join("python", "python312.dll")}
	var locked []string
	for _, k := range keys {
		p := filepath.Join(dest, k)
		f, err := os.OpenFile(p, os.O_WRONLY, 0)
		if err != nil {
			if !os.IsNotExist(err) {
				locked = append(locked, k)
			}
			continue
		}
		f.Close()
	}
	return locked
}

func reportProgress(percent int, status string) {
	statusText.Store(status)
	procPostMessageW.Call(hwndMain, WM_INSTALL_PROGRESS, uintptr(percent), 0)
}

func doInstall(parent, dest string, shortcuts bool) {
	start := time.Now()
	zr, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		fail(err)
		return
	}
	var totalBytes int64
	for _, f := range zr.File {
		totalBytes += int64(f.UncompressedSize64)
	}
	var doneBytes int64
	var skipped []string
	lastReport := time.Time{}
	for _, f := range zr.File {
		target := filepath.Join(parent, filepath.FromSlash(f.Name))
		if f.FileInfo().IsDir() {
			os.MkdirAll(target, 0755)
			continue
		}
		os.MkdirAll(filepath.Dir(target), 0755)
		if err := extractFile(f, target); err != nil {
			// 单文件被占用/杀毒拦截：跳过并记录，装完汇总，不卡死整装。
			skipped = append(skipped, f.Name)
		}
		doneBytes += int64(f.UncompressedSize64)
		if time.Since(lastReport) >= 200*time.Millisecond {
			lastReport = time.Now()
			pct := 0
			if totalBytes > 0 {
				pct = int(doneBytes * 100 / totalBytes)
			}
			reportProgress(pct, fmt.Sprintf(
				"正在安装… %d%%（已用 %s）%s", pct,
				time.Since(start).Round(time.Second), filepath.Base(f.Name)))
		}
	}
	// v1.2.2 覆盖校验：任一文件跳过或版本标记不对 = 安装失败，
	// 绝不报成功留旧版（用户装 v1.2 打开仍 v1.1 的根因之一）。
	verBytes, verr := os.ReadFile(filepath.Join(dest, "VERSION.txt"))
	if len(skipped) > 0 || verr != nil || strings.TrimSpace(string(verBytes)) != appVersion {
		fail(fmt.Errorf("安装未完成：%d 个文件未能覆盖，版本标记=%q（应为 %s）。"+
			"请关闭旧版软件后重新运行安装器。未能覆盖：%s",
			len(skipped), strings.TrimSpace(string(verBytes)), appVersion,
			strings.Join(firstN(skipped, 8), "、")))
		return
	}
	if shortcuts {
		reportProgress(99, "正在创建快捷方式…")
		createShortcuts(dest)
	}
	writeUninstallRegistry(dest)
	msg := "安装完成！已校验版本 v"+appVersion+"。\n\n双击桌面图标「实时语音转中文字幕」打开软件。\n" +
		"首次使用请在「模型设置」里下载识别模型（约1.5GB），翻译可直接用你已装的 Ollama 模型。\n" +
		"字幕字体、颜色、描边在「字幕外观」页调整。"
	resultText.Store(msg)
	procPostMessageW.Call(hwndMain, WM_INSTALL_DONE, 0, 0)
}

func firstN(s []string, n int) []string {
	if len(s) > n {
		return append(s[:n], "…")
	}
	return s
}

func extractFile(f *zip.File, target string) error {
	rc, err := f.Open()
	if err != nil {
		return err
	}
	defer rc.Close()
	// 先写临时文件再改名：覆盖失败不损坏旧文件，杀毒扫描慢也不留半截文件。
	tmp := target + ".installing"
	out, err := os.Create(tmp)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, rc); err != nil {
		out.Close()
		os.Remove(tmp)
		return err
	}
	if err := out.Close(); err != nil {
		os.Remove(tmp)
		return err
	}
	if err := os.Rename(tmp, target); err != nil {
		os.Remove(tmp)
		return err
	}
	return nil
}

func createShortcuts(dest string) {
	home, _ := os.UserHomeDir()
	// v1.3.4：快捷方式指向根目录启动器 exe（带软件图标），启动器再
	// 运行原版 pythonw.exe。绝不改解释器 PE 资源（v1.3 教训）。
	target := filepath.Join(dest, "实时语音转中文字幕.exe")
	args := ""
	icon := filepath.Join(dest, "app.ico")
	links := []string{
		filepath.Join(home, "Desktop", "实时语音转中文字幕.lnk"),
		filepath.Join(home, "AppData", "Roaming", "Microsoft", "Windows",
			"Start Menu", "Programs", "实时语音转中文字幕.lnk"),
	}
	for _, link := range links {
		os.MkdirAll(filepath.Dir(link), 0755)
		script := fmt.Sprintf(
			"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');"+
				"$s.TargetPath='%s';$s.Arguments='\"%s\"';$s.WorkingDirectory='%s';$s.IconLocation='%s,0';$s.Save()",
			link, target, args, dest, icon)
		cmd := exec.Command("powershell", "-NoProfile", "-WindowStyle", "Hidden",
			"-Command", script)
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
		cmd.Run()
		setShortcutAppUserModelID(link)
	}
}


// setShortcutAppUserModelID 给 .lnk 写 System.AppUserModel.ID 属性
// （v1.2.3 任务栏图标强修复）：只设进程 AUMID 时，从运行窗口固定到
// 任务栏生成的快捷方式指向 pythonw.exe，仍显示 Python 图标；快捷方式
// 自带与进程相同的 AUMID 后，任务栏按本应用分组并用快捷方式图标。
// 经 PowerShell 内嵌 C# 调 shell32 SHGetPropertyStoreFromParsingName +
// IPropertyStore.SetValue(PKEY_AppUserModel_ID) 实现，路径走环境变量
// 避免引号转义问题。失败不阻断安装（图标退回旧行为，说明里有手动步骤）。
func setShortcutAppUserModelID(link string) {
	script := `
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
[ComImport, Guid("00021401-0000-0000-C000-000000000046"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore {
  uint GetCount(out uint cProps);
  uint GetAt(uint iProp, out PROPERTYKEY pkey);
  uint GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
  uint SetValue(ref PROPERTYKEY key, ref PROPVARIANT pv);
  uint Commit();
}
[StructLayout(LayoutKind.Sequential, Pack=4)]
struct PROPERTYKEY { public Guid fmtid; public uint pid; }
[StructLayout(LayoutKind.Sequential)]
struct PROPVARIANT {
  public ushort vt; public ushort r1; public ushort r2; public ushort r3;
  public IntPtr ptr; public IntPtr ptr2;
}
public static class ShortcutAppId {
  [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
  static extern uint SHGetPropertyStoreFromParsingName(
    string path, IntPtr bindCtx, uint flags, ref Guid riid,
    [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);
  public static void Set(string path, string appId) {
    Guid iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
    IPropertyStore store;
    uint hr = SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 2,
                                                ref iid, out store);
    if (hr != 0) throw new Exception("SHGetPropertyStore hr=" + hr);
    PROPERTYKEY key = new PROPERTYKEY();
    key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
    key.pid = 5; // PKEY_AppUserModel_ID
    PROPVARIANT pv = new PROPVARIANT();
    pv.vt = 31; // VT_LPWSTR
    pv.ptr = Marshal.StringToCoTaskMemUni(appId);
    try {
      hr = store.SetValue(ref key, ref pv);
      if (hr != 0) throw new Exception("SetValue hr=" + hr);
      hr = store.Commit();
      if (hr != 0) throw new Exception("Commit hr=" + hr);
    } finally { Marshal.FreeCoTaskMem(pv.ptr); }
  }
}
"@
[ShortcutAppId]::Set($env:RS_LINK, $env:RS_APPID)
`
	cmd := exec.Command("powershell", "-NoProfile", "-WindowStyle", "Hidden",
		"-Command", script)
	cmd.Env = append(os.Environ(), "RS_LINK="+link,
		"RS_APPID="+appUserModelID)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	cmd.Run()
}

func writeUninstallRegistry(dest string) {
	var key uintptr
	procCreate := advapi32.NewProc("RegCreateKeyExW")
	procSet := advapi32.NewProc("RegSetValueExW")
	procClose := advapi32.NewProc("RegCloseKey")
	r, _, _ := procCreate.Call(0x80000001,
		uintptr(unsafe.Pointer(utf16(
			`Software\Microsoft\Windows\CurrentVersion\Uninstall\RealtimeSubtitle`))),
		0, 0, 0, 0x20006, 0, uintptr(unsafe.Pointer(&key)), 0)
	if r != 0 {
		return
	}
	defer procClose.Call(key)
	set := func(name, val string) {
		p := utf16(val)
		procSet.Call(key, uintptr(unsafe.Pointer(utf16(name))), 0, 1,
			uintptr(unsafe.Pointer(p)), uintptr((len([]rune(val))+1)*2))
	}
	set("DisplayName", "实时语音转中文字幕 v"+appVersion)
	set("DisplayVersion", appVersion)
	set("InstallLocation", dest)
	set("DisplayIcon", filepath.Join(dest, "app.ico"))
	set("UninstallString", filepath.Join(dest, "卸载.exe"))
	set("Publisher", "567")
}

func fail(err error) {
	resultText.Store("安装出错：" + err.Error())
	procPostMessageW.Call(hwndMain, WM_INSTALL_FAIL, 0, 0)
}
