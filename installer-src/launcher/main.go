// 启动器：无控制台窗口，运行原版 python/pythonw.exe main.py。
// v1.3.1 热修：v1.3 改名+替换 PE 图标资源的解释器副本被 Windows
// 拒绝运行（此应用无法在你的电脑上运行），已回退原版 pythonw.exe，
// 绝不修改解释器 PE 资源。任务栏图标靠 AUMID + 快捷方式图标。
package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"unsafe"
)

func main() {
	if shell32, err := syscall.LoadDLL("shell32.dll"); err == nil {
		if proc, err := shell32.FindProc(
			"SetCurrentProcessExplicitAppUserModelID"); err == nil {
			id, _ := syscall.UTF16PtrFromString(
				"Vencent.RealtimeSubtitle.App.1")
			proc.Call(uintptr(unsafe.Pointer(id)))
		}
	}
	exe, _ := os.Executable()
	dir := filepath.Dir(exe)
	cmd := exec.Command(filepath.Join(dir, "python", "pythonw.exe"),
		filepath.Join(dir, "main.py"))
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	cmd.Start()
}
