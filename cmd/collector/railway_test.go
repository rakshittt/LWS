package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"lws/internal/pricing"
)

func TestRailwayStartup(t *testing.T) {
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	t.Chdir(t.TempDir()) // Simulate a deployment containing only the binary.
	t.Setenv("RAILWAY_SERVICE_ID", "fixture")
	t.Setenv("GW_PRICE_BOOK", "")
	t.Setenv("LWS_COLLECTOR_ADDR", "")
	t.Setenv("PORT", "8080")
	t.Setenv("LWS_FEEDS_JSON", "")
	t.Setenv("LWS_COLLECTOR_DATABASE_URL", "")
	t.Setenv("GW_REDIS_URL", "")
	t.Setenv("LWS_RAILWAY_INGEST_HOST", "")
	if err := start(true); err == nil || err.Error() != "missing GW_REDIS_URL, LWS_RAILWAY_INGEST_HOST, LWS_FEEDS_JSON or LWS_COLLECTOR_DATABASE_URL" {
		t.Fatalf("expected all three missing settings, got %v", err)
	}
	t.Setenv("LWS_FEEDS_JSON", fmt.Sprintf(`[{"id":"sdk","project_id":"pilot","provider":"openai","scope_id":"proj_fixture","sha256":"%x"}]`, sha256.Sum256([]byte("fixture"))))
	t.Setenv("GW_REDIS_URL", "rediss://default:private-marker@redis.invalid:6379")
	t.Setenv("LWS_RAILWAY_INGEST_HOST", "collector.example.org")
	if err := start(true); err != nil {
		t.Fatalf("offline configuration check failed: %v", err)
	}
	t.Setenv("LWS_FEEDS_JSON", "")
	t.Setenv("LWS_COLLECTOR_DATABASE_URL", "postgresql://collector:private-marker@db.invalid/lws")
	if err := start(true); err != nil {
		t.Fatalf("database feed configuration check failed: %v", err)
	}
	t.Setenv("LWS_COLLECTOR_DATABASE_URL", "")
	t.Setenv("LWS_FEEDS_JSON", fmt.Sprintf(`[{"id":"sdk","project_id":"pilot","provider":"openai","scope_id":"proj_fixture","sha256":"%x"}]`, sha256.Sum256([]byte("fixture"))))
	embedded, err := loadBook("", true)
	if err != nil || embedded.SHA256 != book.SHA256 {
		t.Fatal("binary-only deployment must use the same versioned price book")
	}
	if _, err := loadBook("", false); err == nil {
		t.Fatal("missing self-hosted price book must still fail")
	}
	for _, tc := range []struct{ key, value string }{
		{"LWS_FEEDS_JSON", "private-marker"},
		{"LWS_FEEDS_JSON", `[{"sha256":"private-marker"}]`},
		{"GW_REDIS_URL", "https://private-marker.invalid"},
		{"GW_REDIS_URL", "redis://default:private-marker@localhost:6379"},
		{"GW_REDIS_URL", "rediss://"},
		{"GW_REDIS_URL", "rediss://redis.invalid/private-marker"},
		{"GW_PRICE_BOOK", "private-marker.yaml"},
		{"PORT", "private-marker"},
		{"LWS_RAILWAY_INGEST_HOST", "https://private-marker.invalid/"},
		{"LWS_COLLECTOR_ADDR", "private-marker"},
	} {
		t.Run(tc.key, func(t *testing.T) {
			t.Setenv(tc.key, tc.value)
			err := start(true)
			if err == nil || !strings.Contains(err.Error(), tc.key) || strings.Contains(err.Error(), "private-marker") {
				t.Fatal("expected a diagnostic naming the setting without the supplied value")
			}
		})
	}
	if err := os.Mkdir("prices", 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("prices/v0.1.yaml", []byte("private-marker"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := start(true); err == nil || strings.Contains(err.Error(), "private-marker") {
		t.Fatal("invalid price file must fail without exposing YAML")
	}
}

func TestRailwayBoundary(t *testing.T) {
	var outage error
	addr, h, err := railwayIngress("ingest.example.org", "8077", collector{}, func(context.Context) error { return outage })
	if err != nil || addr != "0.0.0.0:8077" {
		t.Fatal(addr, err)
	}
	for _, bad := range []string{"", "0", "65536", "port"} {
		if _, _, err := railwayIngress("ingest.example.org", bad, nil, nil); err == nil {
			t.Fatal("accepted invalid port")
		}
	}
	for _, tc := range []struct {
		method, host, path, proto string
		want                      int
	}{
		{"GET", "healthcheck.railway.app", "/readyz", "", 200},
		{"POST", "ingest.example.org", "/v1/usage-events", "http", 403},
		{"POST", "elsewhere.example.org", "/v1/usage-events", "https", 403},
		{"POST", "ingest.example.org", "/v1/usage-events", "https", 401},
		{"POST", "ingest.example.org", "/v1/responses", "https", 404},
	} {
		r := httptest.NewRequest(tc.method, tc.path, nil)
		r.Host = tc.host
		r.Header.Set("X-Forwarded-Proto", tc.proto)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != tc.want {
			t.Errorf("%v returned %d", tc, w.Code)
		}
	}
	outage = errors.New("private detail")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest("GET", "/readyz", nil))
	if w.Code != 503 || w.Body.Len() != 0 {
		t.Fatal("unsafe readiness response")
	}
}

func TestRailwayAuthenticatedDelivery(t *testing.T) {
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	token := strings.Repeat("s", 32)
	f := feed{ID: "sdk", Project: "pilot", Provider: "openai", Scope: "proj_fixture"}
	var queued string
	inner := collector{feeds: map[[32]byte]feed{sha256.Sum256([]byte(token)): f}, book: book,
		put: func(_ context.Context, body []byte) error { queued = string(body); return nil }}
	_, edge, err := railwayIngress("ingest.example.org", "8080", inner, nil)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC().Add(-time.Minute).Format(time.RFC3339)
	item := strings.NewReplacer("2026-12-05T00:00:00Z", now, "2026-12-05T00:00:02Z", now).
		Replace(fmt.Sprintf(sample, `{"input_tokens":2,"output_tokens":1}`))
	request := httptest.NewRequest("POST", "/v1/usage-events", strings.NewReader("["+item+"]"))
	request.Host = "ingest.example.org"
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Authorization", "Bearer "+token)
	request.Header.Set("X-Forwarded-Proto", "https")
	w := httptest.NewRecorder()
	edge.ServeHTTP(w, request)
	if w.Code != 200 || strings.TrimSpace(w.Body.String()) != `["queued"]` || !strings.Contains(queued, `"project_id":"pilot"`) || strings.Contains(queued, token) {
		t.Fatal("expected a scoped, credential-free event")
	}
}
