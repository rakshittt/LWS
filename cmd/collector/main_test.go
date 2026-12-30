package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"lws/internal/events"
	"lws/internal/pricing"
)

const sample = `{"schema_version":2,"attempt_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","started_at":"2026-12-05T00:00:00Z","finished_at":"2026-12-05T00:00:02Z","status":"ok","stream":true,"provider":"openai","endpoint":"/v1/responses","requested_model":"gpt-5.4-mini","served_model":"gpt-5.4-mini","usage":%s}`

func TestUsageFixtures(t *testing.T) {
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		provider, model, path, fixture string
		want                           int64
	}{
		{"openai", "gpt-5.4-mini", "/v1/responses", "responses-reasoning", 75*750000 + 1186*4500000},
		{"openai", "gpt-5.4-mini", "/v1/chat/completions", "chat-cached", 86*750000 + 1920*75000 + 300*4500000},
		{"anthropic", "claude-haiku-5-5", "/v1/messages", "mixed-cache", 2048*100000 + 1800*10000 + 148*125000 + 100*200000 + 503*500000},
	} {
		raw, err := os.ReadFile("../../testdata/" + tc.provider + "/" + tc.fixture + "-usage.json")
		if err != nil {
			t.Fatal(err)
		}
		body := strings.NewReplacer("gpt-5.4-mini", tc.model, "/v1/responses", tc.path, "openai", tc.provider).Replace(fmt.Sprintf(sample, raw))
		out, err := normalize([]byte(body), feed{ID: "records", Provider: tc.provider}, book, book.EffectiveFrom.Add(time.Hour))
		if err != nil {
			t.Fatal(err)
		}
		var attempt events.Attempt
		if json.Unmarshal(out, &attempt) != nil || attempt.PicoUSD == nil || *attempt.PicoUSD != tc.want ||
			attempt.Reservation != nil || attempt.VirtualKeyID != "" || attempt.Tags.Customer != "unattributed" {
			t.Errorf("incorrect normalized attempt for %s", tc.fixture)
		}
	}
}

func TestRejectBeforeQueueAndReportBackpressure(t *testing.T) {
	token := strings.Repeat("a", 32)
	feeds, err := configuration(fmt.Sprintf(`[{"id":"records","project_id":"local","provider":"openai","scope_id":"proj_local","sha256":"%x"}]`, sha256.Sum256([]byte(token))))
	if err != nil {
		t.Fatal(err)
	}
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	var stream []string
	c := collector{feeds: feeds, book: book, put: func(_ context.Context, b []byte) error {
		stream = append(stream, string(b))
		return errors.New("unavailable")
	}}
	now := time.Now().UTC().Add(-time.Minute).Format(time.RFC3339)
	item := strings.NewReplacer("2026-12-05T00:00:00Z", now, "2026-12-05T00:00:02Z", now).Replace(fmt.Sprintf(sample, "null"))
	send := func(body, auth string) (int, string) {
		req := httptest.NewRequest("POST", "/v1/usage-events", strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+auth)
		req.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		c.ServeHTTP(w, req)
		return w.Code, strings.TrimSpace(w.Body.String())
	}
	if code, _ := send("["+item+"]", "unknown"); code != 401 || len(stream) != 0 {
		t.Fatal("unauthorized publish")
	}
	if code, _ := send(strings.Repeat("x", 257<<10), token); code != 413 || len(stream) != 0 {
		t.Fatal("oversize publish")
	}
	for _, extra := range []string{`"prompt":"secret-marker"`, `"status":"ok"`, `"provider":"anthropic"`, `"headers":{}`,
		`"cost_pico_usd":1`, `"workspace":"other"`, `"tags":{"customer":"a@b.co"}`, `"price_version":"x"`} {
		if _, body := send("[{"+extra+","+item[1:]+"]", token); body != `["rejected"]` {
			t.Fatal("accepted invalid field")
		}
	}
	for _, payload := range stream {
		if payload != `{"feed_id":"records","rejected":true,"schema_version":2}` {
			t.Fatal("unexpected rejection content")
		}
	}
	if _, body := send("["+item+"]", token); body != `["retry"]` || !strings.Contains(stream[len(stream)-1], "missing_usage") {
		t.Fatal("missing usage or backpressure")
	}
}
