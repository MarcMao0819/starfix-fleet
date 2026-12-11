// The local window and its read-only board API share one origin.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"path"
	"strconv"
	"strings"
	"time"
)

type board struct {
	address string
	host    string
	client  *http.Client
}

func portNumber(s string) bool {
	n, err := strconv.Atoi(s)
	return err == nil && n > 0 && n <= 65535 && strconv.Itoa(n) == s
}

func configure(raw, remotePort string) (*board, error) {
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "http" || (u.Hostname() != "127.0.0.1" && u.Hostname() != "localhost") ||
		!portNumber(u.Port()) || (u.Path != "" && u.Path != "/") || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" {
		return nil, errors.New("set -board to http://127.0.0.1:<local-port>")
	}
	if remotePort == "" {
		remotePort = u.Port()
	}
	if !portNumber(remotePort) {
		return nil, errors.New("invalid -host-port")
	}
	return &board{
		address: "http://127.0.0.1:" + u.Port(),
		host:    net.JoinHostPort("127.0.0.1", remotePort),
		client: &http.Client{Timeout: 7 * time.Second, Transport: &http.Transport{MaxIdleConnsPerHost: 4},
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
	}, nil
}

func (b *board) read(ctx context.Context, endpoint, query string) ([]byte, error) {
	u := b.address + endpoint
	if query != "" {
		u += "?" + query
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return nil, err
	}
	req.Host = b.host
	res, err := b.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("board returned HTTP %d", res.StatusCode)
	}
	const limit = 32 << 20
	data, err := io.ReadAll(io.LimitReader(res.Body, limit+1))
	if err != nil || len(data) > limit || !json.Valid(data) {
		return nil, errors.New("invalid board reply")
	}
	return data, nil
}

func (b *board) verify() error {
	data, err := b.read(context.Background(), "/api/identity", "")
	if err != nil {
		return fmt.Errorf("check the board and SSH tunnel: %w", err)
	}
	var id struct {
		Service, Instance string
		Port              int
	}
	if json.Unmarshal(data, &id) != nil || id.Service != "fleet-board-v1" || id.Instance == "" ||
		b.host != net.JoinHostPort("127.0.0.1", strconv.Itoa(id.Port)) {
		return errors.New("unexpected board identity or host port")
	}
	return nil
}

func (b *board) handler(host string, web fs.FS) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
		if r.Host != host || r.Header.Get("Sec-Fetch-Site") == "cross-site" {
			http.Error(w, "local window only", http.StatusForbidden)
			return
		}
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", "GET")
			http.Error(w, "read only", http.StatusMethodNotAllowed)
			return
		}
		switch r.URL.Path {
		case "/api/board", "/api/usage", "/api/transcript", "/api/transcripts", "/api/report":
			data, err := b.read(r.Context(), r.URL.Path, r.URL.RawQuery)
			if err != nil {
				http.Error(w, "board unavailable", http.StatusBadGateway)
				return
			}
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			w.Write(data)
		default:
			name := strings.TrimPrefix(r.URL.Path, "/")
			if name == "" {
				name = "client.html"
			}
			if name != path.Base(name) || (name != "client.html" && path.Ext(name) != ".js" && path.Ext(name) != ".css") {
				http.NotFound(w, r)
				return
			}
			// Use only the packaged resources. No directory listing or local path input.
			data, err := fs.ReadFile(web, name)
			if err != nil {
				http.NotFound(w, r)
				return
			}
			switch path.Ext(name) {
			case ".js":
				w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
			case ".css":
				w.Header().Set("Content-Type", "text/css; charset=utf-8")
			default:
				w.Header().Set("Content-Type", "text/html; charset=utf-8")
			}
			w.Write(data)
		}
	}
}
