package main

import (
	"archive/zip"
	"bufio"
	"io/fs"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

// Opt-in screenshot of the packaged resources and production handler. No Windows
// machine, real terminal, real fleet directory, or personal browser is involved.
func TestPackagedWindow(t *testing.T) {
	output := os.Getenv("FLEET_CAPTURE_DIR")
	if output == "" {
		t.Skip("set FLEET_CAPTURE_DIR for the headless screenshot")
	}
	home := t.TempDir()
	table := filepath.Join(home, "fleet-table.json")
	if err := os.WriteFile(table, []byte(`{"captain":{"backend":"tmux","role":"captain","name":"舰长"},"crew-a":{"backend":"tmux","role":"crew","name":"舰员甲","captain":"captain"}}`), 0600); err != nil {
		t.Fatal(err)
	}
	demo := exec.Command("python3", "../../scripts/fleet-board/server.py", "--demo", "--port", "0")
	demo.Env = []string{"HOME=" + home, "PATH=" + os.Getenv("PATH"), "FLEET_HOME=" + home, "FLEET_TABLE=" + table, "PYTHONDONTWRITEBYTECODE=1"}
	demo.Stderr = os.Stderr
	stdout, err := demo.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := demo.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { demo.Process.Signal(syscall.SIGTERM); demo.Wait() }()
	line, err := bufio.NewReader(stdout).ReadString('\n')
	if err != nil || !strings.HasPrefix(line, "PORT ") {
		t.Fatal(line, err)
	}
	b, err := configure("http://127.0.0.1:"+strings.TrimSpace(strings.TrimPrefix(line, "PORT ")), "")
	if err != nil {
		t.Fatal(err)
	}
	if err = b.verify(); err != nil {
		t.Fatal(err)
	}
	archive, err := zip.OpenReader("build/Starfix-windows-x64.zip")
	if err != nil {
		t.Fatal(err)
	}
	defer archive.Close()
	web, err := fs.Sub(archive, "Fleet/web")
	if err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	host := listener.Addr().String()
	server := http.Server{Handler: b.handler(host, web)}
	go server.Serve(listener)
	defer server.Close()
	browser := exec.Command("python3", "capture.py", "http://"+host+"/", output)
	browser.Stdout = os.Stdout
	browser.Stderr = os.Stderr
	if err := browser.Run(); err != nil {
		t.Fatal(err)
	}
}
