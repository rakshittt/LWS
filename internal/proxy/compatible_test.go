package proxy

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"lws/internal/budget"
	"lws/internal/pricing"
	"lws/internal/providers/openai"
)

func TestCompatibleChat(t *testing.T) {
	const reply = `{"model":"example/text","usage":{"prompt_tokens":12,"completion_tokens":3}}`
	gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.RequestURI() != "/api/v1/chat/completions?fixture=1" ||
			r.Header.Get("Authorization") != "Bearer route-key" || r.Header.Get("X-Gw-Customer") != "" {
			t.Error("upstream did not receive the configured endpoint and credentials")
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, reply)
	})
	origin := *gateway.OpenAI.Origin
	origin.Path = "/api/v1/"
	book, err := pricing.Parse([]byte(`
version: fixture
effective_from: 2025-01-01T00:00:00Z
currency: USD
models:
  - provider: example
    ids: [example/text]
    source: provider fixture
    max_input_tokens: 200
    max_output_tokens: 100
    tiers:
      default:
        rates: {input: 2, output: 3}
`))
	if err != nil {
		t.Fatal(err)
	}
	gateway.Book = book
	gateway.Compatible = map[string]CompatibleUpstream{
		"example": {Upstream: Upstream{Origin: &origin, APIKey: "route-key", Account: "fixture"}},
	}
	req := httptest.NewRequest(http.MethodPost, "/providers/example"+openai.ChatPath+"?fixture=1",
		strings.NewReader(`{"model":"example/text"}`))
	req.Header.Set("Authorization", "Bearer "+testClientKey)
	req.Header.Set("X-Gw-Customer", "customer-42")
	rec := httptest.NewRecorder()
	gateway.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || rec.Body.String() != reply {
		t.Fatalf("unexpected relay response: %d %s", rec.Code, rec.Body.String())
	}
	a := <-attempts
	if a.Provider != "example" || a.ProviderAccount != "fixture" || a.Endpoint != openai.ChatPath ||
		a.Tags.Customer != "customer-42" || a.Usage == nil || a.Usage.Input != 12 ||
		a.Quote.Status != pricing.Unpriced || a.PicoUSD != nil {
		t.Fatalf("unexpected compatible attempt: %+v", a)
	}

	configured := gateway.Compatible["example"]
	configured.StandardUsageRates = true
	gateway.Compatible["example"] = configured
	req = httptest.NewRequest(http.MethodPost, "/providers/example"+openai.ChatPath+"?fixture=1",
		strings.NewReader(`{"model":"example/text"}`))
	req.Header.Set("Authorization", "Bearer "+testClientKey)
	rec = httptest.NewRecorder()
	gateway.ServeHTTP(rec, req)
	a = <-attempts
	if rec.Code != http.StatusOK || a.Quote.Status != pricing.Priced || a.PicoUSD == nil || *a.PicoUSD != 33_000_000 {
		t.Fatalf("expected the opted-in compatible rate to apply: %+v", a)
	}

	gateway.Budget = &budget.Gate{
		Book: gateway.Book,
		Policies: []budget.Policy{
			{ID: "cap", Project: "local", Scope: "customer", Value: "*", Window: "utc_day", HardNanoUSD: 1000},
		},
	}
	req = httptest.NewRequest(http.MethodPost, "/providers/example"+openai.ChatPath,
		strings.NewReader(`{"model":"example/text"}`))
	req.Header.Set("Authorization", "Bearer "+testClientKey)
	rec = httptest.NewRecorder()
	gateway.ServeHTTP(rec, req)
	if rec.Code != http.StatusTooManyRequests || !strings.Contains(rec.Body.String(), budget.Unbounded) {
		t.Fatalf("hard budget did not reject an unbounded provider: %d", rec.Code)
	}
}

func TestCompatibleStreamingDoesNotForceOptions(t *testing.T) {
	const frames = "data: {\"model\":\"local\",\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":2}}\n\ndata: [DONE]\n\n"
	const request = `{"model":"local","stream":true}`
	gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if string(body) != request || r.Header.Get("Authorization") != "" {
			t.Error("keyless route changed its input body or forwarded credentials")
		}
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, frames)
	})
	origin := *gateway.OpenAI.Origin
	origin.Path = "/v1"
	gateway.Compatible = map[string]CompatibleUpstream{
		"local": {Upstream: Upstream{Origin: &origin, Account: "local"}},
	}
	req := httptest.NewRequest(http.MethodPost, "/providers/local"+openai.ChatPath, strings.NewReader(request))
	req.Header.Set("Authorization", "Bearer "+testClientKey)
	rec := httptest.NewRecorder()
	gateway.ServeHTTP(rec, req)
	a := <-attempts
	if rec.Code != http.StatusOK || rec.Body.String() != frames || a.Usage == nil || a.Usage.Output != 2 {
		t.Fatal("compatible SSE bytes or returned usage did not match the fixture")
	}
}
