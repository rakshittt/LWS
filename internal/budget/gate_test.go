package budget

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"lws/internal/attribution"
	"lws/internal/events"
	"lws/internal/pricing"
)

func testRedis(t *testing.T) *redis.Client {
	t.Helper()
	binary, err := exec.LookPath("redis-server")
	if err != nil {
		t.Skip("redis-server is required for Redis integration tests")
	}
	dir, err := os.MkdirTemp("/tmp", "lws-redis-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	socket := filepath.Join(dir, "redis.sock")
	process := exec.Command(binary, "--port", "0", "--unixsocket", socket, "--save", "", "--appendonly", "no", "--dir", dir)
	if err := process.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = process.Process.Signal(os.Interrupt)
		_ = process.Wait()
	})
	client, err := events.RedisClient("unix://" + socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = client.Close() })
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	for ctx.Err() == nil {
		if client.Ping(ctx).Err() == nil {
			return client
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("temporary Redis did not start")
	return nil
}

func testGate(t *testing.T, client *redis.Client, policies ...Policy) *Gate {
	t.Helper()
	book, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	return &Gate{Redis: client, Book: book, Policies: policies, Timeout: 500 * time.Millisecond,
		FingerprintKey: []byte("an-integration-test-fingerprint-key")}
}

func attempt(id string) events.Attempt {
	return events.Attempt{
		AttemptID: id, Provider: "openai", RequestedModel: "gpt-5.4-mini", Endpoint: "/v1/chat/completions", ProjectID: "test", VirtualKeyID: "key",
		Tags: attribution.Tags{Customer: "customer", Feature: "feature", RunID: "run"}, StartedAt: time.Now().UTC(),
	}
}

var textRequest = Request{CompletionCap: 1, Tier: "default"}
var inputA = []byte(`{"input":[{"role":"user","content":"a"}]}`)
var inputAReordered = []byte(`{"stream": true, "input":[{"content":"a","role":"user"}]}`)
var inputB = []byte(`{"input":[{"role":"user","content":"b"}]}`)

func TestAtomicReservationAndSoftAlert(t *testing.T) {
	client := testRedis(t)
	gate := testGate(t, client,
		Policy{ID: "key-day", Project: "test", Scope: "key", Value: "key", Window: "utc_day", HardNanoUSD: 500_000_000},
		Policy{ID: "customer-month", Project: "test", Scope: "customer", Value: "customer", Window: "utc_month",
			SoftNanoUSD: 100, HardNanoUSD: 1_000_000_000})
	ctx := context.Background()
	var group sync.WaitGroup
	admitted := make(chan *Reservation, 16)
	for i := range 16 {
		group.Go(func() {
			reservation, denial := gate.Begin(ctx, attempt(fmt.Sprint(i)), textRequest, inputA)
			if denial == "" {
				admitted <- reservation
			} else if denial != "budget_exceeded" {
				t.Errorf("unexpected denial: %q", denial)
			}
		})
	}
	group.Wait()
	if len(admitted) != 1 {
		t.Fatalf("expected exactly one admission, got %d", len(admitted))
	}
	hold := <-admitted
	actual := int64(100_000)
	for range 2 {
		result := gate.Finish(ctx, hold, &actual, true)
		if result.State != "settled" || len(result.SoftBudgets) != 1 || result.SoftBudgets[0] != "customer-month" {
			t.Fatalf("settlement or replay lost soft alert: %+v", result)
		}
	}
	for _, key := range hold.keys[4:] {
		if charged := client.HGet(ctx, key, "used").Val(); charged != "100" {
			t.Fatalf("duplicate or rejected reservation changed spend to %q", charged)
		}
	}
}

func TestRunLimitsAndUnknownUsage(t *testing.T) {
	gate := testGate(t, testRedis(t), Policy{ID: "run", Project: "test", Scope: "run", Value: "*",
		Window: "run", Concurrent: 1, Repeat: 1, HardNanoUSD: 900_000_000})
	ctx := context.Background()
	first, reason := gate.Begin(ctx, attempt("first"), textRequest, inputA)
	if reason != "" {
		t.Fatal(reason)
	}
	if _, reason = gate.Begin(ctx, attempt("second"), textRequest, inputB); reason != "run_concurrency" {
		t.Fatalf("concurrency denial = %q", reason)
	}
	audit := gate.Finish(ctx, first, nil, true)
	if audit.State != "pending_usage" || audit.ActualNanoUSD != nil {
		t.Fatalf("unknown usage released its exposure: %+v", audit)
	}
	if _, reason = gate.Begin(ctx, attempt("third"), textRequest, inputAReordered); reason != "prompt_loop" {
		t.Fatalf("loop denial = %q", reason)
	}
	fourth, reason := gate.Begin(ctx, attempt("fourth"), textRequest, inputB)
	if reason != "" {
		t.Fatalf("inflight slot was not released: %q", reason)
	}
	gate.Finish(ctx, fourth, nil, true)
	if _, reason = gate.Begin(ctx, attempt("fifth"), textRequest, []byte(`{"input":"other"}`)); reason != "budget_exceeded" {
		t.Fatalf("unknown spend allowed overrun: %q", reason)
	}
}

func TestUnavailableRedisAndWriter(t *testing.T) {
	ctx := context.Background()
	p := Policy{ID: "key", Project: "test", Scope: "key", Value: "*", Window: "utc_day", HardNanoUSD: 1_000_000_000}
	gate := testGate(t, nil, p)
	hold, reason := gate.Begin(ctx, attempt("fail-open"), textRequest, inputA)
	if reason != "" || gate.Finish(ctx, hold, nil, true).State != "bypassed" {
		t.Fatal("fail-open did not allow the request")
	}
	gate.Policies[0].FailClosed = true
	if _, reason = gate.Begin(ctx, attempt("fail-closed"), textRequest, inputA); reason != Unavailable {
		t.Fatalf("strict Redis outage: %q", reason)
	}
	gate.Redis, gate.RequireLedger = testRedis(t), true
	if _, reason = gate.Begin(ctx, attempt("writer-offline"), textRequest, inputA); reason != "ledger_unavailable" {
		t.Fatalf("strict PostgreSQL outage: %q", reason)
	}
	if err := gate.Redis.Set(ctx, WriterHeartbeatKey, "1", time.Second).Err(); err != nil {
		t.Fatal(err)
	}
	if _, reason = gate.Begin(ctx, attempt("writer-online"), textRequest, inputA); reason != "" {
		t.Fatalf("writer recovered but request was denied: %q", reason)
	}
}
