// Command replay verifies one saved, single-scope day without a database or network.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"time"

	"lws/internal/pricing"
)

type day struct {
	Provider string    `json:"provider"`
	Scope    string    `json:"scope_id"`
	Date     string    `json:"day_utc"`
	Bill     *int64    `json:"bill_pico_usd"`
	Version  string    `json:"price_version"`
	SHA      string    `json:"price_sha256"`
	Attempts []attempt `json:"attempts"`
}

type attempt struct {
	ID       string          `json:"attempt_id"`
	Started  time.Time       `json:"started_at"`
	Customer string          `json:"customer"`
	Model    string          `json:"served_model"`
	Tier     string          `json:"service_tier"`
	Usage    json.RawMessage `json:"usage"`
	Saved    *int64          `json:"cost_pico_usd"`
}

type result struct {
	ID       string        `json:"attempt_id"`
	Original pricing.Quote `json:"original"`
	Proposed pricing.Quote `json:"proposed"`
	Delta    *int64        `json:"delta_pico_usd"`
}

type totals struct {
	Known        int64  `json:"known_pico_usd"`
	Attributed   int64  `json:"attributed_pico_usd"`
	Unattributed int64  `json:"unattributed_pico_usd"`
	Unresolved   int    `json:"unresolved"`
	Gap          *int64 `json:"gap_pico_usd"`
}

type preview struct {
	Day         string   `json:"day_utc"`
	Bill        int64    `json:"bill_pico_usd"`
	OriginalSHA string   `json:"original_sha256"`
	ProposedSHA string   `json:"proposed_sha256"`
	Original    totals   `json:"original"`
	Proposed    totals   `json:"proposed"`
	Attempts    []result `json:"attempts"`
}

func (t *totals) add(customer string, cost *int64) error {
	if cost == nil {
		t.Unresolved++
		return nil
	}
	if *cost > math.MaxInt64-t.Known {
		return errors.New("daily subtotal exceeds integer range")
	}
	t.Known += *cost
	if customer == "" || customer == "unattributed" {
		t.Unattributed += *cost
	} else {
		t.Attributed += *cost
	}
	return nil
}

func readUsage(raw json.RawMessage) (*pricing.Usage, error) {
	if len(raw) == 0 {
		return nil, nil
	}
	var values map[string]*int64
	if err := json.Unmarshal(raw, &values); err != nil {
		return nil, errors.New("invalid usage")
	}
	var u pricing.Usage
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&u); err != nil {
		return nil, errors.New("invalid usage fields")
	}
	for _, v := range values {
		if v == nil {
			return nil, nil
		}
	}
	if values["input_tokens"] == nil || values["output_tokens"] == nil {
		return nil, nil
	}
	return &u, nil
}

func quote(b *pricing.Book, provider string, a attempt, u *pricing.Usage) pricing.Quote {
	if u != nil && a.Started.Before(b.EffectiveFrom) {
		return pricing.Quote{Status: pricing.Unpriced}
	}
	return b.Cost(provider, a.Model, a.Tier, u)
}

func replay(r io.Reader, original, proposed *pricing.Book) (*preview, error) {
	var input day
	dec := json.NewDecoder(r)
	dec.DisallowUnknownFields()
	if dec.Decode(&input) != nil || dec.Decode(new(any)) != io.EOF {
		return nil, errors.New("expected one metadata-only day")
	}
	start, err := time.Parse(time.DateOnly, input.Date)
	if err != nil || input.Bill == nil || *input.Bill < 0 || input.Scope == "" ||
		(input.Provider != "openai" && input.Provider != "anthropic") || len(input.Attempts) == 0 {
		return nil, errors.New("invalid day, bill, scope or attempts")
	}
	if original.Version != input.Version || original.SHA256 != input.SHA || proposed.Version == original.Version {
		return nil, errors.New("price versions do not match replay requirements")
	}
	p := &preview{Day: input.Date, Bill: *input.Bill, OriginalSHA: input.SHA, ProposedSHA: proposed.SHA256}
	seen := make(map[string]bool)
	for i, a := range input.Attempts {
		if a.ID == "" || seen[a.ID] || a.Started.Before(start) || !a.Started.Before(start.AddDate(0, 0, 1)) {
			return nil, fmt.Errorf("invalid identity or UTC day at row %d", i+1)
		}
		seen[a.ID] = true
		u, err := readUsage(a.Usage)
		if err != nil {
			return nil, fmt.Errorf("row %d: %w", i+1, err)
		}
		row := result{ID: a.ID, Original: quote(original, input.Provider, a, u), Proposed: quote(proposed, input.Provider, a, u)}
		old, next := row.Original.PicoUSD, row.Proposed.PicoUSD
		if (old == nil) != (a.Saved == nil) || old != nil && *old != *a.Saved {
			return nil, fmt.Errorf("cannot reproduce original charge at row %d", i+1)
		}
		if old != nil && next != nil {
			delta := *next - *old
			row.Delta = &delta
		}
		if err := p.Original.add(a.Customer, old); err != nil {
			return nil, err
		}
		if err := p.Proposed.add(a.Customer, next); err != nil {
			return nil, err
		}
		p.Attempts = append(p.Attempts, row)
	}
	for _, t := range []*totals{&p.Original, &p.Proposed} {
		if t.Unresolved == 0 {
			gap := p.Bill - t.Known
			t.Gap = &gap
		}
	}
	return p, nil
}

// The local correction worker passes bounded batches over stdin. No temporary
// files, customer identifiers or database credentials are needed by the child.
func batch(r io.Reader, w io.Writer) error {
	var input struct {
		Original string
		Proposed string
		Day      json.RawMessage
	}
	dec := json.NewDecoder(io.LimitReader(r, 8<<20))
	dec.DisallowUnknownFields()
	if dec.Decode(&input) != nil || dec.Decode(new(any)) != io.EOF {
		return errors.New("invalid preview batch")
	}
	before, err := pricing.Parse([]byte(input.Original))
	if err != nil {
		return errors.New("invalid original book")
	}
	after, err := pricing.Parse([]byte(input.Proposed))
	if err != nil {
		return errors.New("invalid proposed book")
	}
	p, err := replay(bytes.NewReader(input.Day), before, after)
	if err != nil {
		return err
	}
	return json.NewEncoder(w).Encode(p)
}

func run(args []string, w io.Writer) error {
	if len(args) == 1 && args[0] == "--batch" {
		return batch(os.Stdin, w)
	}
	if len(args) != 3 {
		return errors.New("usage: replay DAY.json ORIGINAL.yaml PROPOSED.yaml")
	}
	file, err := os.Open(args[0])
	if err != nil {
		return errors.New("cannot open replay input")
	}
	defer file.Close()
	original, err := pricing.Load(args[1])
	if err != nil {
		return errors.New("cannot load original price book")
	}
	proposed, err := pricing.Load(args[2])
	if err != nil {
		return errors.New("cannot load proposed price book")
	}
	p, err := replay(file, original, proposed)
	if err != nil {
		return err
	}
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	return enc.Encode(p)
}

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
