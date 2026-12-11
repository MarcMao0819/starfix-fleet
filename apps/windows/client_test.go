package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"testing/fstest"
)

func TestConfiguration(t *testing.T) {
	for _, raw := range []string{"", "https://127.0.0.1:81", "http://board.example:81", "http://user@localhost:81", "http://localhost:81/api/board", "http://localhost:81?board=x", "http://localhost:0", "http://localhost:65536"} {
		if _, err := configure(raw, ""); err == nil {
			t.Errorf("accepted %q", raw)
		}
	}
	if _, err := configure("http://localhost:81", "x"); err == nil {
		t.Fatal("accepted invalid host port")
	}
	b, err := configure("http://localhost:81/", "")
	if err != nil || b.address != "http://127.0.0.1:81" || b.host != "127.0.0.1:81" {
		t.Fatal(b, err)
	}
}

func TestForwardedBoard(t *testing.T) {
	var routes []string
	reply := `{"service":"fleet-board-v1","port":81,"instance":"fixture"}`
	remote := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != "127.0.0.1:81" || r.Method != "GET" || r.Header.Get("Cookie") != "" {
			t.Errorf("unexpected request: %s %s", r.Method, r.Host)
		}
		routes = append(routes, r.URL.RequestURI())
		if r.URL.Path == "/api/identity" {
			io.WriteString(w, reply)
			return
		}
		io.WriteString(w, `{"messages":[{"text":"hello"}]}`)
	}))
	defer remote.Close()
	b, err := configure(remote.URL, "81")
	if err != nil {
		t.Fatal(err)
	}
	if err := b.verify(); err != nil {
		t.Fatal(err)
	}
	host := "127.0.0.1:82"
	window := b.handler(host, fstest.MapFS{"client.html": {Data: []byte("shared client")}})
	for _, tc := range []struct {
		method, route, host, site string
		status                    int
	}{
		{"GET", "/api/transcript?member=crew", host, "same-origin", 200},
		{"POST", "/api/board", host, "", 405},
		{"GET", "/api/send", host, "", 404},
		{"GET", "/api/board", "other.example", "", 403},
		{"GET", "/api/board", host, "cross-site", 403},
		{"GET", "/", host, "none", 200},
	} {
		req := httptest.NewRequest(tc.method, tc.route, nil)
		req.Host = tc.host
		req.Header.Set("Sec-Fetch-Site", tc.site)
		req.Header.Set("Cookie", "fixture=local")
		res := httptest.NewRecorder()
		window(res, req)
		if res.Code != tc.status {
			t.Errorf("%+v: %d", tc, res.Code)
		}
		if tc.route == "/api/transcript?member=crew" && res.Body.String() != `{"messages":[{"text":"hello"}]}` {
			t.Fatal("transcript changed")
		}
	}
	if fmt.Sprint(routes) != "[/api/identity /api/transcript?member=crew]" {
		t.Fatal(routes)
	}
	reply = `{"service":"other","port":81,"instance":"fixture"}`
	if b.verify() == nil {
		t.Fatal("accepted wrong identity")
	}
}

func TestRejectRedirect(t *testing.T) {
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { t.Error("followed redirect") }))
	defer target.Close()
	remote := httptest.NewServer(http.RedirectHandler(target.URL, http.StatusFound))
	defer remote.Close()
	b, err := configure(remote.URL, "")
	if err != nil {
		t.Fatal(err)
	}
	if b.verify() == nil {
		t.Fatal("accepted redirect")
	}
}
