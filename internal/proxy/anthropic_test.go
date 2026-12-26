package proxy

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"lws/internal/pricing"
	"lws/internal/providers/anthropic"
)

func TestAnthropicMessages(t *testing.T) {
	usage, err := os.ReadFile("../../testdata/anthropic/mixed-cache-usage.json")
	if err != nil {
		t.Fatal(err)
	}
	for _, stream := range []bool{false, true} {
		t.Run(fmt.Sprintf("stream=%t", stream), func(t *testing.T) {
			body := fmt.Sprintf(`{"model":"claude-opus-5-5","stream":%t,"messages":[{"role":"user","content":[{"type":"text","text":"private","cache_control":{"type":"ephemeral","ttl":"1h"}}]}],"thinking":{"type":"adaptive"},"tools":[{"name":"lookup","input_schema":{"type":"object"}}]}`, stream)
			reply := fmt.Sprintf(`{"model":"claude-opus-5-5","usage":%s}`, usage)
			media := "application/json"
			if stream {
				media = "text/event-stream"
				reply = "event: message_start\ndata: {\"type\":\"message_start\",\"message\":" + strings.ReplaceAll(reply, "\n", "") + "}\n\n" +
					"event: message_delta\ndata: {\"type\":\"message_delta\",\"usage\":{\"output_tokens\":503}}\n\n" +
					"event: message_delta\ndata: {\"type\":\"message_delta\",\"usage\":{\"output_tokens\":504,\"output_tokens_details\":{\"thinking_tokens\":130}}}\n\n" +
					"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n"
			}
			gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, r *http.Request) {
				got, _ := io.ReadAll(r.Body)
				if string(got) != body || r.Header.Get("X-Api-Key") != "provider-test-key" ||
					r.Header.Get("Anthropic-Version") != "2023-06-01" || r.Header.Get("Anthropic-Beta") != "example-beta" {
					t.Error("Anthropic request fields or credentials changed")
				}
				w.Header().Set("Content-Type", media)
				w.Header().Set("Request-Id", "anthropic-test")
				_, _ = io.WriteString(w, reply)
			})
			gateway.Anthropic = gateway.OpenAI
			req := httptest.NewRequest(http.MethodPost, anthropic.MessagesPath, strings.NewReader(body))
			req.Header.Set("X-Api-Key", testClientKey)
			req.Header.Set("Anthropic-Beta", "example-beta")
			w := httptest.NewRecorder()
			gateway.ServeHTTP(w, req)
			if w.Code != 200 || w.Body.String() != reply {
				t.Fatal("response did not pass through")
			}
			want := int64(20_152_000_000)
			if stream {
				want += 20_000_000
			}
			a := <-attempts
			if a.PicoUSD == nil || *a.PicoUSD != want || a.Usage.Input != 4096 ||
				a.Provider != "anthropic" || a.ProviderID != "anthropic-test" {
				t.Fatalf("wrong cache or cumulative usage cost: %+v, %+v", a, a.Usage)
			}
			if stream && a.Usage.Reasoning != 130 {
				t.Fatal("thinking usage was missing")
			}
		})
	}
}

func TestIncompleteAnthropicStream(t *testing.T) {
	gateway, attempts := fixtureGateway(t, func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, "event: message_start\ndata: {\"type\":\"message_start\",\"message\":{\"model\":\"claude-opus-5-5\",\"usage\":{\"input_tokens\":25,\"output_tokens\":1}}}\n\n")
	})
	gateway.Anthropic = gateway.OpenAI
	req := httptest.NewRequest(http.MethodPost, anthropic.MessagesPath, strings.NewReader(`{"model":"claude-opus-5-5","stream":true}`))
	req.Header.Set("X-Api-Key", testClientKey)
	gateway.ServeHTTP(httptest.NewRecorder(), req)
	a := <-attempts
	if a.Status != "interrupted" || a.Quote.Status != pricing.MissingUsage || a.PicoUSD != nil || a.Quote.Evidence != nil {
		t.Fatal("an incomplete stream must not produce a billable charge from partial usage")
	}
}
