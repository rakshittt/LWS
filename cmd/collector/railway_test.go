package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"lws/internal/pricing"
)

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
	inner := collector{map[[32]byte]feed{sha256.Sum256([]byte(token)): f}, book,
		func(_ context.Context, body []byte) error { queued = string(body); return nil }}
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
