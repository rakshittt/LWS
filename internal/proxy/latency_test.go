package proxy

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"lws/internal/budget"
	"lws/internal/events"
	"lws/internal/providers/openai"
)

// Opt-in because machine load affects an HTTP latency measurement.
func TestLocalLatency(t *testing.T) {
	if os.Getenv("LWS_LATENCY_TEST") != "1" {
		t.Skip("set LWS_LATENCY_TEST=1 to run the local 1000 RPS check")
	}
	rps := 1000
	if value := os.Getenv("LWS_LATENCY_RPS"); value != "" {
		requested, err := strconv.Atoi(value)
		if err != nil || requested <= 0 {
			t.Fatal("LWS_LATENCY_RPS must be a positive integer")
		}
		rps = requested
	}
	for _, stream := range []bool{false, true} {
		name, body := "json", `{"model":"gpt-5.4-mini"}`
		if stream {
			name, body = "sse_ttfb", `{"model":"gpt-5.4-mini","stream":true,"stream_options":{"include_usage":true}}`
		}
		t.Run(name, func(t *testing.T) {
			gateway, _ := fixtureGateway(t, func(w http.ResponseWriter, _ *http.Request) {
				if stream {
					w.Header().Set("Content-Type", "text/event-stream")
					io.WriteString(w, "data: {\"model\":\"gpt-5.4-mini\",\"usage\":{\"prompt_tokens\":5,\"completion_tokens\":5}}\n\n")
					w.(http.Flusher).Flush()
					io.WriteString(w, "data: [DONE]\n\n")
					return
				}
				w.Header().Set("Content-Type", "application/json")
				io.WriteString(w, `{"model":"gpt-5.4-mini","usage":{"prompt_tokens":5,"completion_tokens":5}}`)
			})
			gateway.Record = nil
			if redisURL := os.Getenv("LWS_LATENCY_REDIS_URL"); redisURL != "" {
				client, err := events.RedisClient(redisURL)
				if err != nil {
					t.Fatal(err)
				}
				t.Cleanup(func() { _ = client.Close() })
				if err := client.Ping(t.Context()).Err(); err != nil {
					t.Fatal("latency test Redis is unreachable")
				}
				gateway.Budget = &budget.Gate{
					Redis: client, Book: gateway.Book, Timeout: 8 * time.Millisecond,
					Policies: []budget.Policy{{ID: "local-latency", Project: "local", Scope: "key",
						Value: "local", Window: "utc_day", HardNanoUSD: 9_000_000_000_000_000, FailClosed: true}},
				}
			}
			proxyHTTP := httptest.NewServer(gateway)
			defer proxyHTTP.Close()
			direct, directOK := loadHTTP(t, gateway.OpenAI.Origin.String()+openai.ChatPath, body, stream, rps)
			proxied, proxiedOK := loadHTTP(t, proxyHTTP.URL+openai.ChatPath, body, stream, rps)
			overhead := max(0, proxied-direct)
			t.Logf("direct p99=%s (%d successful), proxied p99=%s (%d successful), added p99=%s at %d scheduled requests/sec",
				direct, directOK, proxied, proxiedOK, overhead, rps)
			if rejected := gateway.BudgetUnavailableCount(); rejected > 0 {
				t.Logf("budget dependency rejections: %d", rejected)
			}
			if overhead >= 10*time.Millisecond {
				t.Errorf("added p99 %s must be below 10ms", overhead)
			}
		})
	}
}

func loadHTTP(t *testing.T, endpoint, requestBody string, firstByte bool, rps int) (time.Duration, int) {
	t.Helper()
	const count = 3000
	client := Client()
	defer client.CloseIdleConnections()
	client.Timeout = 5 * time.Second
	measure := func() (time.Duration, error) {
		req, err := http.NewRequestWithContext(context.Background(), "POST", endpoint, strings.NewReader(requestBody))
		if err != nil {
			return 0, err
		}
		req.Header.Set("Authorization", "Bearer "+testClientKey)
		req.Header.Set("Content-Type", "application/json")
		start := time.Now()
		resp, err := client.Do(req)
		if err != nil {
			return 0, err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			var reply struct {
				Error struct{ Type string }
			}
			_ = json.NewDecoder(io.LimitReader(resp.Body, 2048)).Decode(&reply)
			return 0, fmt.Errorf("load test returned HTTP %d (%s)", resp.StatusCode, reply.Error.Type)
		}
		if firstByte {
			var first [1]byte
			if _, err := io.ReadFull(resp.Body, first[:]); err != nil {
				return 0, err
			}
		}
		firstElapsed := time.Since(start)
		_, err = io.Copy(io.Discard, resp.Body)
		if firstByte {
			return firstElapsed, err
		}
		return time.Since(start), err
	}
	for range 100 {
		if _, err := measure(); err != nil {
			t.Fatal(err)
		}
	}
	samples := make([]time.Duration, count)
	var group sync.WaitGroup
	start := time.Now()
	for i := range samples {
		offset := time.Duration(i) * time.Second / time.Duration(rps)
		if delay := time.Until(start.Add(offset)); delay > 0 {
			time.Sleep(delay)
		}
		group.Go(func() {
			duration, err := measure()
			if err != nil {
				t.Error(err)
				return
			}
			samples[i] = duration
		})
	}
	group.Wait()
	samples = slices.DeleteFunc(samples, func(sample time.Duration) bool { return sample == 0 })
	if len(samples) == 0 {
		t.Fatal("no successful latency samples")
	}
	slices.Sort(samples)
	return samples[(len(samples)*99+99)/100-1], len(samples)
}
