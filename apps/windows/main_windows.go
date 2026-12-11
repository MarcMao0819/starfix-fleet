package main

import (
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"
	"unsafe"
)

func edgePath() (string, error) { return installedEdge() }

func run() error {
	target := flag.String("board", os.Getenv("FLEET_BOARD_URL"), "loopback HTTP origin of the board or SSH forward")
	port := flag.String("host-port", os.Getenv("FLEET_BOARD_HOST_PORT"), "actual board port when different from local port")
	hostMode := flag.Bool("host", false, "run the host panel on this computer")
	// A deployed custom script tree keeps its existing board unless explicitly selected.
	bundled := os.Getenv("FLEET_HOST_SEND_PY") == "" && os.Getenv("FLEET_SCRIPTS_DIR") == ""
	wezterm := flag.Bool("wezterm", bundled, "use the native WezTerm host")
	home := flag.String("fleet-home", os.Getenv("FLEET_HOME"), "fleet folder for host mode")
	flag.Parse()
	if integratedMode(*hostMode, *wezterm, *target) {
		folder, err := fleetHome(*home, os.Getenv("LOCALAPPDATA"))
		if err != nil {
			return err
		}
		edge, err := edgePath()
		if err != nil {
			return err
		}
		exe, err := os.Executable()
		if err != nil {
			return err
		}
		return commander(folder, filepath.Dir(exe), edge)
	}
	if *hostMode {
		return runHost(*home, *wezterm)
	}
	b, err := configure(*target, *port)
	if err != nil {
		return err
	}
	if err := b.verify(); err != nil {
		return err
	}
	edge, err := edgePath()
	if err != nil {
		return err
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	web := os.DirFS(filepath.Join(filepath.Dir(exe), "web"))
	if _, err := fs.Stat(web, "client.html"); err != nil {
		return errors.New("extract the entire Starfix archive first")
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer listener.Close()
	host := listener.Addr().String()
	server := &http.Server{Handler: b.handler(host, web), ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 30 * time.Second}
	go server.Serve(listener)
	defer server.Close()
	profile, err := os.MkdirTemp("", "fleet-window-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(profile)
	return exec.Command(edge, "--app=http://"+host+"/", "--user-data-dir="+profile,
		"--no-first-run", "--disable-background-mode", "--disable-extensions", "--disable-sync").Run()
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "Starfix:", err)
		message, _ := syscall.UTF16PtrFromString(err.Error())
		title, _ := syscall.UTF16PtrFromString("Starfix")
		syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0,
			uintptr(unsafe.Pointer(message)), uintptr(unsafe.Pointer(title)), 0x10)
		os.Exit(1)
	}
}
