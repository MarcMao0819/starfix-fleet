package main

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/fstest"
)

func TestFreshInstallAndUpgradeStayOff(t *testing.T) {
	home := t.TempDir()
	if readHostStatus(home).Enabled {
		t.Fatal("fresh install turned send on")
	}
	old := `{"enabled":true,"revision":0,"paired":[{"alias":"旧电脑","fingerprint":"SHA256:aaaaaaaaaaaaaaaa","token":"old-token"}]}`
	if err := os.WriteFile(filepath.Join(home, "remote-send.json"), []byte(old), 0o600); err != nil {
		t.Fatal(err)
	}
	if readHostStatus(home).Enabled {
		t.Fatal("upgrade left send on")
	}
}

func TestStatusHidesCredentials(t *testing.T) {
	home := t.TempDir()
	raw := `{"revision":1,"enabled":true,"paired":[{"alias":"书房的 Mac","fingerprint":"SHA256:abcdabcdabcdabcd","token":"secret-token-value"}],"pending":[],"recent":[]}`
	if err := os.WriteFile(filepath.Join(home, "remote-send.json"), []byte(raw), 0o600); err != nil {
		t.Fatal(err)
	}
	panel := hostPanel{home: home, web: fstest.MapFS{"host.html": {Data: []byte("主机")}}}
	req := httptest.NewRequest(http.MethodGet, "/api/host-status", nil)
	req.Host = "127.0.0.1:9"
	res := httptest.NewRecorder()
	panel.handler("127.0.0.1:9")(res, req)
	body := res.Body.String()
	if res.Code != 200 || !strings.Contains(body, "书房的 Mac") || strings.Contains(body, "secret-token-value") {
		t.Fatal(res.Code, body)
	}
}

func TestOpeningRequiresTheExactSentence(t *testing.T) {
	home := t.TempDir()
	script := filepath.Join(t.TempDir(), "fake.py")
	if err := os.WriteFile(script, []byte("import pathlib, sys\nhome = sys.argv[sys.argv.index('--home')+1]\npathlib.Path(home, 'called.txt').write_text('\\n'.join(sys.argv), encoding='utf-8')\npathlib.Path(home, 'remote-send.json').write_text('{\"revision\":1,\"enabled\":true,\"paired\":[],\"pending\":[],\"recent\":[]}', encoding='utf-8')\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	panel := hostPanel{home: home, script: script, python: "python3", web: fstest.MapFS{}}
	handler := panel.handler("127.0.0.1:9")
	bad := httptest.NewRequest(http.MethodPost, "/api/host-enable", strings.NewReader(`{"confirm":"打开"}`))
	bad.Host = "127.0.0.1:9"
	res := httptest.NewRecorder()
	handler(res, bad)
	if res.Code != http.StatusBadRequest {
		t.Fatal(res.Code)
	}
	if _, err := os.Stat(filepath.Join(home, "called.txt")); !os.IsNotExist(err) {
		t.Fatal("rejected confirm still called the host")
	}
	good := httptest.NewRequest(http.MethodPost, "/api/host-enable", strings.NewReader(`{"confirm":"`+confirmText+`"}`))
	good.Host = "127.0.0.1:9"
	res = httptest.NewRecorder()
	handler(res, good)
	if res.Code != http.StatusNoContent || !readHostStatus(home).Enabled {
		t.Fatal(res.Code, readHostStatus(home))
	}
	cross := httptest.NewRequest(http.MethodGet, "/api/host-status", nil)
	cross.Host = "127.0.0.1:9"
	cross.Header.Set("Sec-Fetch-Site", "cross-site")
	res = httptest.NewRecorder()
	handler(res, cross)
	if res.Code != http.StatusForbidden {
		t.Fatal(res.Code)
	}
}
