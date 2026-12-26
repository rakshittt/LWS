package proxy

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"testing"

	"lws/internal/attribution"
	"lws/internal/budget"
	"lws/internal/events"
	"lws/internal/pricing"
	"lws/internal/providers/openai"
)

const testClientKey = "client-test-key"

func TestBudgetDependencyRejectIsCountedBeforeForwarding(t *testing.T) {
	gateway, _ := fixtureGateway(t, func(http.ResponseWriter, *http.Request) {
		t.Error("a fail-closed request with unavailable Redis reached the provider")
	})
	gateway.Budget = &budget.Gate{Book: gateway.Book, Policies: []budget.Policy{{
		ID: "strict", Project: "local", Scope: "key", Value: "local", Window: "utc_day",
		HardNanoUSD: 9_000_000_000_000_000, FailClosed: true,
	}}}
	req := httptest.NewRequest(http.MethodPost, openai.ResponsesPath,
		strings.NewReader(`{"model":"gpt-5.4-mini","max_output_tokens":4}`))
	req.Header.Set("Authorization", "Bearer "+testClientKey)
	response := httptest.NewRecorder()
	gateway.ServeHTTP(response, req)
	started, finished := gateway.ForwardCounts()
	if response.Code != http.StatusServiceUnavailable || gateway.BudgetUnavailableCount() != 1 || started != 0 || finished != 0 {
		t.Fatalf("dependency rejection status=%d rejected=%d forwarded=%d/%d", response.Code, gateway.BudgetUnavailableCount(), started, finished)
	}
}

func fixtureGateway(t testing.TB, handler http.HandlerFunc) (*Gateway, <-chan events.Attempt) {
	t.Helper()
	upstream := httptest.NewServer(handler)
	t.Cleanup(upstream.Close)
	origin, err := url.Parse(upstream.URL)
	if err != nil {
		t.Fatal(err)
	}
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	keys, err := attribution.LoadKeys("", testClientKey)
	if err != nil {
		t.Fatal(err)
	}
	attempts := make(chan events.Attempt, 8)
	return &Gateway{
		OpenAI: Upstream{Origin: origin, APIKey: "provider-test-key", Account: "test"},
		Book:   book, Keys: keys, Client: Client(), Record: func(a events.Attempt) { attempts <- a },
	}, attempts
}

func TestOpenAINonStreaming(t *testing.T) {
	for _, test := range []struct {
		name, path, fixture     string
		cost, cached, reasoning int64
	}{
		{"ChatCached", openai.ChatPath, "chat-cached-usage.json", 1_558_500_000, 1920, 0},
		{"ResponsesReasoning", openai.ResponsesPath, "responses-reasoning-usage.json", 5_393_250_000, 0, 1024},
	} {
		t.Run(test.name, func(t *testing.T) {
			usage, err := os.ReadFile("../../testdata/openai/" + test.fixture)
			if err != nil {
				t.Fatal(err)
			}
			body := []byte(" { \"model\":\"gpt-5.4-mini\", \"input\":\"private prompt\" } ")
			reply := fmt.Sprintf("{\"model\":\"gpt-5.4-mini-2026-03-17\",\"usage\":%s,\"content\":\"private reply\"}\n", usage)
			gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, r *http.Request) {
				upstreamBody, _ := io.ReadAll(r.Body)
				if !bytes.Equal(upstreamBody, body) || r.URL.Path != test.path ||
					r.Header.Get("Authorization") != "Bearer provider-test-key" || r.Header.Get("X-Gw-Customer") != "" {
					t.Error("upstream request body, path, or headers differ")
				}
				w.Header().Set("Content-Type", "application/json")
				w.Header().Set("X-Request-Id", "upstream-123")
				_, _ = io.WriteString(w, reply)
			})
			req := httptest.NewRequest(http.MethodPost, test.path, bytes.NewReader(body))
			req.Header.Set("Authorization", "Bearer "+testClientKey)
			req.Header.Set("X-Gw-Customer", "customer-1")
			rec := httptest.NewRecorder()
			gateway.ServeHTTP(rec, req)
			if rec.Code != 200 || rec.Body.String() != reply || rec.Header().Get("X-Request-Id") != "upstream-123" {
				t.Fatalf("unexpected response status or payload: %d", rec.Code)
			}
			a := <-attempts
			if a.Quote.Status != pricing.Priced || a.PicoUSD == nil || *a.PicoUSD != test.cost ||
				a.Usage == nil || a.Usage.CacheRead != test.cached || a.Usage.Reasoning != test.reasoning {
				t.Fatalf("unexpected accounting event: %+v, usage %+v", a, a.Usage)
			}
			if a.Tags.Customer != "customer-1" || a.Tags.Feature != attribution.Unattributed ||
				a.ProviderID != "upstream-123" || a.PriceSHA256 == "" {
				t.Fatalf("unexpected metadata: %+v", a)
			}
			if a.Quote.Evidence == nil {
				t.Fatal("priced attempt is missing cost evidence")
			}
			var total, tokens, cached int64
			for _, charge := range a.Quote.Evidence.Charges {
				if charge.CostPicoUSD != charge.Tokens*charge.RatePicoUSDPerToken {
					t.Fatalf("inconsistent charge: %+v", charge)
				}
				total += charge.CostPicoUSD
				tokens += charge.Tokens
				if charge.Component == "cache_read" {
					cached = charge.Tokens
				}
			}
			if total != test.cost || tokens != a.Usage.Input+a.Usage.Output || cached != test.cached {
				t.Fatalf("cost evidence failed to reproduce provider usage and cost: %+v", a.Quote.Evidence)
			}
			serialized, err := json.Marshal(a)
			if err != nil {
				t.Fatal(err)
			}
			for _, secret := range []string{"private prompt", "private reply", "provider-test-key", testClientKey} {
				if bytes.Contains(serialized, []byte(secret)) {
					t.Fatal("metadata contained request content or credentials")
				}
			}
		})
	}
}

func TestGatewayErrorsAndUnknownRates(t *testing.T) {
	for _, test := range []struct {
		name, key, reply               string
		upstreamStatus, expectedStatus int
		costStatus                     pricing.Status
	}{
		{"bad key", "wrong", "", 500, 401, ""},
		{"provider error", testClientKey, `{"error":{"message":"rate limited"}}`, 429, 429, pricing.MissingUsage},
		{"unknown model", testClientKey, `{"model":"unknown","usage":{"input_tokens":10,"output_tokens":4}}`, 200, 200, pricing.Unpriced},
		{"invalid usage", testClientKey, `{"model":"gpt-5.4-mini","usage":{"input_tokens":1,"output_tokens":1,"input_tokens_details":{"cached_tokens":2}}}`, 200, 200, pricing.InvalidUsage},
		{"unsupported units", testClientKey, `{"model":"gpt-5.4-mini","usage":{"input_tokens":1,"output_tokens":1},"tool_usage":{"web_search":{"num_requests":1}}}`, 200, 200, pricing.UnsupportedUsage},
	} {
		t.Run(test.name, func(t *testing.T) {
			gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, _ *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(test.upstreamStatus)
				_, _ = io.WriteString(w, test.reply)
			})
			req := httptest.NewRequest(http.MethodPost, openai.ResponsesPath, strings.NewReader(`{"model":"gpt-5.4-mini"}`))
			req.Header.Set("Authorization", "Bearer "+test.key)
			rec := httptest.NewRecorder()
			gateway.ServeHTTP(rec, req)
			if rec.Code != test.expectedStatus {
				t.Fatalf("status = %d, want %d", rec.Code, test.expectedStatus)
			}
			if test.costStatus == "" {
				select {
				case <-attempts:
					t.Fatal("unauthenticated request produced an attempt")
				default:
				}
				return
			}
			a := <-attempts
			if a.Quote.Status != test.costStatus || a.PicoUSD != nil || a.Quote.Evidence != nil || rec.Body.String() != test.reply {
				t.Fatal("expected provider bytes and a null ledger cost with the corresponding status")
			}
		})
	}
}
