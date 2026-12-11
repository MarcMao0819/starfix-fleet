package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const confirmText = "打开以后，配对过的那台 Mac 上的 Fleet 能往这台电脑的舰队里发话，等于能让它们干活。确定打开吗？"

type hostPerson struct {
	Alias       string `json:"alias"`
	Fingerprint string `json:"fingerprint"`
}

type hostEvent struct {
	At     string `json:"at"`
	Alias  string `json:"alias"`
	Member string `json:"member"`
	Result string `json:"result"`
}

type hostStatus struct {
	Port    int          `json:"port,omitempty"`
	Enabled bool         `json:"enabled"`
	Paired  []hostPerson `json:"paired"`
	Pending []hostPerson `json:"pending"`
	Recent  []hostEvent  `json:"recent"`
}

type hostPanel struct {
	home   string
	script string
	python string
	port   int
	web    fs.FS
}

func readHostStatus(home string) hostStatus {
	empty := hostStatus{Paired: []hostPerson{}, Pending: []hostPerson{}, Recent: []hostEvent{}}
	data, err := os.ReadFile(filepath.Join(home, "remote-send.json"))
	if err != nil {
		return empty
	}
	var raw struct {
		Revision int          `json:"revision"`
		Enabled  bool         `json:"enabled"`
		Paired   []hostPerson `json:"paired"`
		Pending  []hostPerson `json:"pending"`
		Recent   []hostEvent  `json:"recent"`
	}
	if json.Unmarshal(data, &raw) != nil || raw.Revision != 1 {
		return empty
	}
	if raw.Paired == nil {
		raw.Paired = []hostPerson{}
	}
	if raw.Pending == nil {
		raw.Pending = []hostPerson{}
	}
	if raw.Recent == nil {
		raw.Recent = []hostEvent{}
	}
	return hostStatus{Enabled: raw.Enabled, Paired: raw.Paired, Pending: raw.Pending, Recent: raw.Recent}
}

func (p hostPanel) call(args ...string) error {
	python := p.python
	if python == "" {
		python = "python3"
	}
	cmd := exec.Command(python, append([]string{p.script}, args...)...)
	cmd.Env = append(os.Environ(), "PYTHONDONTWRITEBYTECODE=1", "PYTHONUTF8=1")
	out, err := cmd.CombinedOutput()
	if err != nil {
		return errors.New(strings.TrimSpace(string(out)))
	}
	return nil
}

func fingerprintOK(value string) bool {
	if !strings.HasPrefix(value, "SHA256:") || len(value) < 16 || len(value) > 100 {
		return false
	}
	for _, ch := range value[len("SHA256:"):] {
		if (ch < 'A' || ch > 'Z') && (ch < 'a' || ch > 'z') && (ch < '0' || ch > '9') && ch != '+' && ch != '/' && ch != '=' {
			return false
		}
	}
	return true
}

func (p hostPanel) handler(host string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'")
		if r.Host != host || r.Header.Get("Sec-Fetch-Site") == "cross-site" {
			http.Error(w, "local window only", http.StatusForbidden)
			return
		}
		switch r.URL.Path {
		case "/api/host-status":
			if r.Method != http.MethodGet {
				http.Error(w, "read only", http.StatusMethodNotAllowed)
				return
			}
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			status := readHostStatus(p.home)
			status.Port = p.port
			json.NewEncoder(w).Encode(status)
		case "/api/host-enable", "/api/host-disable", "/api/host-allow", "/api/host-revoke":
			if r.Method != http.MethodPost {
				http.Error(w, "post only", http.StatusMethodNotAllowed)
				return
			}
			var body struct {
				Confirm     string `json:"confirm"`
				Fingerprint string `json:"fingerprint"`
			}
			if err := json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&body); err != nil && !errors.Is(err, io.EOF) {
				http.Error(w, "bad request", http.StatusBadRequest)
				return
			}
			var err error
			switch r.URL.Path {
			case "/api/host-enable":
				if body.Confirm != confirmText {
					http.Error(w, "confirm first", http.StatusBadRequest)
					return
				}
				err = p.call("enable", "--home", p.home, "--confirm", confirmText)
			case "/api/host-disable":
				err = p.call("disable", "--home", p.home)
			default:
				if !fingerprintOK(body.Fingerprint) {
					http.Error(w, "bad fingerprint", http.StatusBadRequest)
					return
				}
				command := "allow"
				if r.URL.Path == "/api/host-revoke" {
					command = "revoke"
				}
				err = p.call(command, "--home", p.home, "--fingerprint", body.Fingerprint)
			}
			if err != nil {
				http.Error(w, "not changed", http.StatusBadGateway)
				return
			}
			w.WriteHeader(http.StatusNoContent)
		case "/", "/host.html", "/host.js":
			name := "host.js"
			kind := "text/javascript; charset=utf-8"
			if r.URL.Path != "/host.js" {
				name = "host.html"
				kind = "text/html; charset=utf-8"
			}
			data, err := fs.ReadFile(p.web, name)
			if err != nil {
				http.NotFound(w, r)
				return
			}
			w.Header().Set("Content-Type", kind)
			w.Write(data)
		default:
			http.NotFound(w, r)
		}
	}
}

func serveHost(panel hostPanel) (string, *http.Server, error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return "", nil, err
	}
	server := &http.Server{Handler: panel.handler(listener.Addr().String()), ReadHeaderTimeout: 5 * time.Second}
	go server.Serve(listener)
	return "http://" + listener.Addr().String() + "/", server, nil
}

func runHost(home string, wezterm bool) error {
	if home == "" {
		return errors.New("用 -fleet-home 指明这台电脑的舰队文件夹")
	}
	script := os.Getenv("FLEET_HOST_SEND_PY")
	if script == "" {
		dir := os.Getenv("FLEET_SCRIPTS_DIR")
		if dir == "" {
			exe, err := os.Executable()
			if err != nil {
				return err
			}
			dir = filepath.Join(filepath.Dir(exe), "scripts")
		}
		script = filepath.Join(dir, "fleet-board", "host_send.py")
	}
	python, err := exec.LookPath("python")
	if err != nil {
		python, err = exec.LookPath("python3")
	}
	if err != nil {
		return errors.New("找不到 Python。请安装 Python 3.9 或更高版本，并重新打开主机")
	}
	if err := os.MkdirAll(home, 0700); err != nil {
		return err
	}
	panel := hostPanel{home: home, script: script, python: python}
	if err := panel.call("migrate", "--home", home); err != nil {
		return err
	}
	serverScript := "server.py"
	if wezterm {
		serverScript = "wezterm_host.py"
	}
	board := exec.Command(python, "-u", filepath.Join(filepath.Dir(script), serverScript), "--port", "0")
	board.Env = append(os.Environ(), "FLEET_HOME="+home, "FLEET_HOST_SEND=1", "PYTHONDONTWRITEBYTECODE=1", "PYTHONUTF8=1")
	board.Stderr = os.Stderr
	output, err := board.StdoutPipe()
	if err != nil {
		return err
	}
	if err := board.Start(); err != nil {
		return err
	}
	defer func() {
		board.Process.Kill()
		board.Wait()
	}()
	// Publish the port of this child, even if another instance left an old port file.
	reader := bufio.NewReader(output)
	line, err := reader.ReadString('\n')
	if err != nil || !strings.HasPrefix(line, "PORT ") {
		return errors.New("主机看板没有启动，请查看本窗口中的 Python 错误")
	}
	panel.port, err = strconv.Atoi(strings.TrimSpace(strings.TrimPrefix(line, "PORT ")))
	if err != nil || panel.port < 1 || panel.port > 65535 {
		return errors.New("主机看板没有返回有效端口")
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	panel.web = os.DirFS(filepath.Join(filepath.Dir(exe), "web"))
	url, server, err := serveHost(panel)
	if err != nil {
		return err
	}
	defer server.Close()
	edge, err := edgePath()
	if err != nil {
		return err
	}
	profile, err := os.MkdirTemp("", "fleet-host-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(profile)
	return exec.Command(edge, "--app="+url, "--user-data-dir="+profile,
		"--no-first-run", "--disable-background-mode", "--disable-extensions", "--disable-sync").Run()
}
