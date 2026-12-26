package main

import (
	"context"
	"crypto/subtle"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"

	"lws/internal/events"
	"lws/internal/proxy"
)

func gatewayHandler(gateway *proxy.Gateway, publisher *events.Publisher, client *redis.Client, token string) http.Handler {
	if token == "" {
		return gateway
	}
	expected := []byte("Bearer " + token)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/metrics" {
			gateway.ServeHTTP(w, r)
			return
		}
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), expected) != 1 {
			w.Header().Set("WWW-Authenticate", "Bearer")
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", http.MethodGet)
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		started, finished := gateway.ForwardCounts()
		metric(w, "lws_gateway_forward_started_total", "counter", started)
		metric(w, "lws_gateway_forward_finished_total", "counter", finished)
		metric(w, "lws_gateway_budget_unavailable_total", "counter", gateway.BudgetUnavailableCount())
		if publisher != nil {
			depth, dropped := publisher.QueueStats()
			metric(w, "lws_gateway_publish_queue_depth", "gauge", depth)
			metric(w, "lws_gateway_delivery_dropped_total", "counter", dropped)
		}
		if client != nil {
			writeStreamMetrics(w, r.Context(), client)
		}
	})
}

func metric(w http.ResponseWriter, name, kind string, value any) {
	_, _ = fmt.Fprintf(w, "# TYPE %s %s\n%s %v\n", name, kind, name, value)
}

func writeStreamMetrics(w http.ResponseWriter, ctx context.Context, client *redis.Client) {
	ctx, cancel := context.WithTimeout(ctx, 100*time.Millisecond)
	defer cancel()
	pipeline := client.Pipeline()
	length := pipeline.XLen(ctx, events.StreamKey)
	oldest := pipeline.XRangeN(ctx, events.StreamKey, "-", "+", 1)
	if _, err := pipeline.Exec(ctx); err != nil {
		metric(w, "lws_ledger_stream_available", "gauge", 0)
		return
	}
	metric(w, "lws_ledger_stream_available", "gauge", 1)
	metric(w, "lws_ledger_stream_depth", "gauge", length.Val())
	age := int64(0)
	if rows := oldest.Val(); len(rows) > 0 {
		stamp, _, _ := strings.Cut(rows[0].ID, "-")
		if millis, err := strconv.ParseInt(stamp, 10, 64); err == nil {
			age = max(0, (time.Now().UnixMilli()-millis)/1000)
		}
	}
	metric(w, "lws_ledger_stream_oldest_seconds", "gauge", age)
}
