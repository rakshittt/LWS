package main

import (
	"bytes"
	"encoding/json"
	"math"
	"os"
	"strings"
	"testing"
	"time"

	"lws/internal/pricing"
)

const data = "../../testdata/replay/"

func TestPreviewIsRepeatable(t *testing.T) {
	var first, second bytes.Buffer
	args := []string{data + "day.json", data + "original.yaml", data + "corrected.yaml"}
	for _, w := range []*bytes.Buffer{&first, &second} {
		if err := run(args, w); err != nil {
			t.Fatal(err)
		}
	}
	if !bytes.Equal(first.Bytes(), second.Bytes()) {
		t.Fatal("replay changed output")
	}
	var p preview
	if err := json.Unmarshal(first.Bytes(), &p); err != nil {
		t.Fatal(err)
	}
	const usd = pricing.PicoPerUSD
	if p.Bill != 1000*usd || p.Original.Known != 950*usd || p.Original.Attributed != 850*usd ||
		p.Proposed.Known != 990*usd || p.Proposed.Attributed != 890*usd ||
		p.Original.Unattributed != 100*usd || p.Proposed.Unattributed != 100*usd ||
		*p.Original.Gap != 50*usd || *p.Proposed.Gap != 10*usd {
		t.Fatal("wrong daily totals")
	}
	for i, want := range []int64{40 * usd, 0, 0} {
		row := p.Attempts[i]
		if *row.Delta != want {
			t.Fatalf("wrong delta at %d", i)
		}
		for j, old := range row.Original.Evidence.Charges {
			next := row.Proposed.Evidence.Charges[j]
			if old.Component != next.Component || old.Tokens != next.Tokens || next.CostPicoUSD-old.CostPicoUSD != want {
				t.Fatal("unexpected component change")
			}
		}
	}
	if len(p.Attempts[1].Original.Evidence.Charges) != 3 {
		t.Fatal("reasoning must be included in output")
	}
}

func TestRejectUnverifiableInputs(t *testing.T) {
	input, err := os.ReadFile(data + "day.json")
	if err != nil {
		t.Fatal(err)
	}
	old, err := pricing.Load(data + "original.yaml")
	if err != nil {
		t.Fatal(err)
	}
	next, err := pricing.Load(data + "corrected.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, pair := range [][2]string{
		{"400000000000000", "400000000000001"}, {"second", "first"}, {"2026-10-03T23", "2026-10-04T00"},
		{"synthetic-v1", "previous"}, {"29a7bf", "000000"}, {"\"input_tokens\": 100000", "\"prompt\": \"secret-marker\""},
		{"\"output_tokens\": 0", "\"output_tokens\": null"},
	} {
		raw := strings.Replace(string(input), pair[0], pair[1], 1)
		if p, e := replay(strings.NewReader(raw), old, next); p != nil || e == nil || strings.Contains(e.Error(), "secret-marker") {
			t.Errorf("unsafe replay: %s", pair[0])
		}
	}
	raw := strings.Replace(string(input), "\"output_tokens\": 0", "\"output_tokens\": null", 1)
	raw = strings.Replace(raw, "400000000000000", "null", 1)
	p, err := replay(strings.NewReader(raw), old, next)
	if err != nil {
		t.Fatal(err)
	}
	if p.Proposed.Unresolved != 1 || p.Proposed.Gap != nil || p.Attempts[0].Delta != nil ||
		p.Attempts[0].Original.Status != pricing.MissingUsage {
		t.Fatal("missing usage treated as zero")
	}
	var sum totals
	cost := int64(math.MaxInt64)
	if sum.add("", &cost) != nil || sum.add("", &cost) == nil {
		t.Fatal("overflow")
	}
}

func TestHistoricalBoundaryAndMixedCache(t *testing.T) {
	b, err := pricing.Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	a := attempt{Model: "claude-haiku-5-5", Tier: "default", Started: b.EffectiveFrom}
	u := &pricing.Usage{Input: 100000, Output: 503, CacheRead: 1800, CacheWrite5m: 148, CacheWrite1h: 100}
	q := quote(b, "anthropic", a, u)
	if q.Status != pricing.Priced || q.Evidence.LongContext || len(q.Evidence.Charges) != 5 ||
		*q.PicoUSD != 97952*100000+1800*10000+148*125000+100*200000+503*500000 {
		t.Fatal("bad mixed cache price")
	}
	u.Input++
	if !quote(b, "anthropic", a, u).Evidence.LongContext {
		t.Fatal("missed long context tier")
	}
	a.Started = a.Started.Add(-time.Nanosecond)
	if quote(b, "anthropic", a, u).Status != pricing.Unpriced {
		t.Fatal("used future price")
	}
}
