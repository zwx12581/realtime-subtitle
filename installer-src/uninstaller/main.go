// 卸载程序：确认后删除安装目录、快捷方式和注册表卸载项
package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"unsafe"
)

var user32 = syscall.NewLazyDLL("user32.dll")
var advapi32 = syscall.NewLazyDLL("advapi32.dll")

func utf16(s string) *uint16 {
	p, _ := syscall.UTF16PtrFromString(s)
	return p
}

func main() {
	exe, _ := os.Executable()
	dir := filepath.Dir(exe)
	r, _, _ := user32.NewProc("MessageBoxW").Call(0,
		uintptr(unsafe.Pointer(utf16(
			"确定卸载「实时语音转中文字幕」吗？\n安装文件夹（含已下载模型和设置）会被删除。"))),
		uintptr(unsafe.Pointer(utf16("卸载"))), 0x24) // MB_YESNO|MB_ICONQUESTION
	if r != 6 { // IDYES
		return
	}
	home, _ := os.UserHomeDir()
	for _, link := range []string{
		filepath.Join(home, "Desktop", "实时语音转中文字幕.lnk"),
		filepath.Join(home, "AppData", "Roaming", "Microsoft", "Windows",
			"Start Menu", "Programs", "实时语音转中文字幕.lnk"),
	} {
		os.Remove(link)
	}
	advapi32.NewProc("RegDeleteTreeW").Call(0x80000001,
		uintptr(unsafe.Pointer(utf16(
			`Software\Microsoft\Windows\CurrentVersion\Uninstall\RealtimeSubtitle`))))
	// 自己在安装目录里，借 cmd 延迟删除整个目录
	script := fmt.Sprintf("timeout /t 2 /nobreak >nul & rmdir /s /q \"%s\"", dir)
	cmd := exec.Command("cmd", "/c", script)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	cmd.Start()
	user32.NewProc("MessageBoxW").Call(0,
		uintptr(unsafe.Pointer(utf16("卸载完成。"))),
		uintptr(unsafe.Pointer(utf16("卸载"))), 0x40)
}
