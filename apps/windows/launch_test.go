package main

import (
	"archive/zip"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestDoubleClickAndExistingModes(t *testing.T) {
	for _, tc := range []struct {
		host, wez  bool
		target     string
		integrated bool
	}{
		{false, true, "", true}, {false, false, "", true}, {true, true, "", true},
		{false, true, "http://localhost:81", false}, {true, false, "", false},
	} {
		if integratedMode(tc.host, tc.wez, tc.target) != tc.integrated {
			t.Fatal(tc)
		}
	}
	base := filepath.Join(t.TempDir(), "本机 用户")
	got, err := fleetHome("", base)
	if err != nil || got != filepath.Join(base, "Starfix", "fleet") {
		t.Fatal(got, err)
	}
	got, err = fleetHome(base, "")
	if err != nil || got != base {
		t.Fatal(got, err)
	}
	if _, err = fleetHome("", ""); err == nil {
		t.Fatal("accepted missing home")
	}
}

func TestMissingPythonAndEdge(t *testing.T) {
	tmp := t.TempDir()
	t.Setenv("PATH", tmp)
	if _, err := pythonPath(); err == nil || !strings.Contains(err.Error(), "PATH") {
		t.Fatal(err)
	}
	for _, v := range []string{"ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"} {
		t.Setenv(v, tmp)
	}
	if _, err := installedEdge(); err == nil {
		t.Fatal("accepted missing Edge")
	}
	file := filepath.Join(tmp, "Microsoft", "Edge", "Application", "msedge.exe")
	if err := os.MkdirAll(filepath.Dir(file), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(file, []byte("fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := installedEdge(); err != nil || got != file {
		t.Fatal(got, err)
	}
}

// Run this test executable as an Edge stand-in inside the production Go → Python → browser process tree.
func TestMain(m *testing.M) {
	if len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "--app=") && os.Getenv("STARFIX_TEST_WINDOW") != "" {
		if err := inspectWindow(strings.TrimPrefix(os.Args[1], "--app=")); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		os.Exit(0)
	}
	os.Exit(m.Run())
}

func inspectWindow(raw string) error {
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() != "127.0.0.1" || len(u.Fragment) < 32 {
		return fmt.Errorf("invalid local window launch")
	}
	client := &http.Client{Timeout: 5 * time.Second}
	data := func(path string, key string) ([]byte, error) {
		req, err := http.NewRequest(http.MethodGet, "http://"+u.Host+path, nil)
		if err != nil {
			return nil, err
		}
		req.Header.Set("X-Starfix-Window", key)
		res, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer res.Body.Close()
		if res.StatusCode != 200 {
			return nil, fmt.Errorf("status %d", res.StatusCode)
		}
		return io.ReadAll(res.Body)
	}
	page, err := data("/", "")
	if err != nil || !strings.Contains(string(page), "commander.js") {
		return fmt.Errorf("missing command page")
	}
	if _, err = data("/api/host-status", ""); err == nil {
		return fmt.Errorf("unauthenticated status accessible")
	}
	reply, err := data("/api/host-status", u.Fragment)
	if err != nil {
		return err
	}
	var status hostStatus
	if err = json.Unmarshal(reply, &status); err != nil || status.Enabled || status.Port <= 0 {
		return fmt.Errorf("invalid initial remote access state")
	}
	if _, err = data("/api/board", u.Fragment); err != nil {
		return err
	}
	if os.Getenv("FLEET_CAPTURE_DIR") != "" {
		render := exec.Command("python3", "capture.py", "--commander", raw)
		if err := render.Run(); err != nil {
			return fmt.Errorf("command window render failed: %w", err)
		}
	}
	return os.WriteFile(os.Getenv("STARFIX_TEST_WINDOW"), []byte(fmt.Sprintf("%s\n127.0.0.1:%d", u.Host, status.Port)), 0600)
}

func TestIntegratedPackagedProcessTree(t *testing.T) {
	archive, err := zip.OpenReader("build/Starfix-windows-x64.zip")
	if err != nil {
		t.Fatal(err)
	}
	defer archive.Close()
	files, err := fs.Sub(archive, "Fleet")
	if err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	dir := filepath.Join(root, "解压 空格")
	if err = os.CopyFS(dir, files); err != nil {
		t.Fatal(err)
	}
	browser, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(root, "ports")
	t.Setenv("STARFIX_TEST_WINDOW", marker)
	if err = commander(filepath.Join(root, "舰队 资料"), dir, browser); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(marker)
	if err != nil {
		t.Fatal(err)
	}
	for _, address := range strings.Split(string(data), "\n") {
		if conn, err := net.DialTimeout("tcp", address, time.Second); err == nil {
			conn.Close()
			t.Fatalf("port still open: %s", address)
		}
	}
}
