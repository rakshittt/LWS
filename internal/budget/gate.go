package budget

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strconv"
	"time"

	"github.com/redis/go-redis/v9"

	"lws/internal/attribution"
	"lws/internal/events"
	"lws/internal/pricing"
)

const WriterHeartbeatKey = "lws:writer:healthy"

const (
	Unavailable = "budget_unavailable"
	Unbounded   = "budget_bound_unavailable"
)

type Gate struct {
	Redis          *redis.Client
	Policies       []Policy
	Book           *pricing.Book
	FingerprintKey []byte
	Timeout        time.Duration
	RequireLedger  bool
}

type Request struct {
	Model      string   `json:"model"`
	Stream     bool     `json:"stream"`
	Tier       string   `json:"service_tier"`
	Speed      string   `json:"speed"`
	Geography  string   `json:"inference_geo"`
	Modalities []string `json:"modalities"`
	Tools      []struct {
		Type string `json:"type"`
	} `json:"tools"`
	Background        bool            `json:"background"`
	CompletionWindow  string          `json:"completion_window"`
	ContextManagement json.RawMessage `json:"context_management"`
	Container         json.RawMessage `json:"container"`
	OutputCap         int64           `json:"max_output_tokens"`
	CompletionCap     int64           `json:"max_completion_tokens"`
	MaxTokens         int64           `json:"max_tokens"`
	Choices           *int64          `json:"n"`
}

type Reservation struct {
	id        string
	keys      []string
	policies  []configuredWindow
	nanoUSD   int64
	hasLease  bool
	uncertain bool
}

func (r *Reservation) Audit(state string, softBudgets []string) *events.Reservation {
	record := &events.Reservation{ID: r.id, State: state, ReservedNanoUSD: r.nanoUSD, SoftBudgets: softBudgets}
	for _, p := range r.policies {
		record.Windows = append(record.Windows, events.BudgetWindow{BudgetID: p.ID, Window: p.Start})
	}
	return record
}

//go:embed reserve.lua
var reserveLua string

//go:embed settle.lua
var settleLua string

var reserve = redis.NewScript(reserveLua)
var settle = redis.NewScript(settleLua)

func (g *Gate) Begin(ctx context.Context, attempt events.Attempt, req Request, raw []byte) (*Reservation, string) {
	r := &Reservation{id: attempt.AttemptID}
	prefix := "lws:budget:"
	run := digest(attempt.ProjectID, attempt.Tags.RunID)
	r.keys = []string{prefix + "reservation:" + r.id, prefix + "active:" + run, prefix + "repeat:" + run, WriterHeartbeatKey}

	var strict, hard bool
	var maxConcurrent, maxRepeat int
	for _, p := range g.Policies {
		value := scopeValue(p.Scope, attempt)
		if p.Project != attempt.ProjectID || (p.Scope == "run" && value == attribution.Unattributed) ||
			(p.Value != "*" && p.Value != value) {
			continue
		}
		period, end := window(p.Window, attempt.StartedAt)
		r.policies = append(r.policies, configuredWindow{
			ID: p.ID, Start: period, Hard: p.HardNanoUSD, Soft: p.SoftNanoUSD,
			Expires: end.Add(callTimeout).UnixMilli(),
		})
		r.keys = append(r.keys, prefix+"window:"+digest(p.ID, value, period))
		strict = strict || p.FailClosed
		hard = hard || p.HardNanoUSD > 0
		maxConcurrent = stricter(maxConcurrent, p.Concurrent)
		maxRepeat = stricter(maxRepeat, p.Repeat)
	}
	if len(r.policies) == 0 {
		return nil, ""
	}
	var boundOK bool
	if req.canBound(attempt.Provider) {
		cap, choices := req.output(attempt.Endpoint)
		tier := req.Tier
		switch {
		case tier == "priority" && attempt.Provider == "openai":
			tier = "fast"
		case tier == "" && attempt.Provider == "openai":
			tier = "auto"
		case tier == "" || tier == "standard_only":
			tier = "default"
		}
		pico, ok := g.Book.MaxCost(attempt.Provider, attempt.RequestedModel, tier, cap, choices, attempt.StartedAt)
		boundOK = ok
		r.nanoUSD = pricing.BudgetNanoUSD(pico)
		boundOK = boundOK && r.nanoUSD <= maxLuaAmount
	}
	if !boundOK && hard {
		return nil, Unbounded
	}
	if !boundOK {
		r.nanoUSD = 0
	}
	if maxRepeat > 0 {
		r.keys[2] += ":" + fingerprint(g.FingerprintKey, attempt, raw)
	}
	r.hasLease = maxConcurrent > 0
	policies, _ := json.Marshal(r.policies)
	if g.Redis == nil {
		if strict {
			return nil, Unavailable
		}
		r.uncertain = true
		return r, ""
	}
	ctx, cancel := context.WithTimeout(ctx, g.Timeout)
	defer cancel()
	result, err := reserve.Run(ctx, g.Redis, r.keys, r.id, r.nanoUSD, attempt.StartedAt.UnixMilli(),
		attempt.StartedAt.Add(callTimeout+time.Minute).UnixMilli(), binary(strict && g.RequireLedger),
		maxConcurrent, maxRepeat, string(policies)).Text()
	if err != nil {
		r.uncertain = true
		if strict {
			return r, Unavailable
		}
		return r, ""
	}
	if result != "ok" {
		return nil, result
	}
	return r, ""
}

func (g *Gate) Finish(ctx context.Context, r *Reservation, picoUSD *int64, forwarded bool) *events.Reservation {
	if r == nil {
		return nil
	}
	amount := int64(-1)
	if picoUSD != nil {
		amount = pricing.BudgetNanoUSD(*picoUSD)
	}
	if !forwarded {
		amount = 0
	}
	if g.Redis == nil {
		return r.Audit("bypassed", nil)
	}
	ctx, cancel := context.WithTimeout(ctx, max(30*time.Millisecond, g.Timeout))
	defer cancel()
	policies, _ := json.Marshal(r.policies)
	result, err := settle.Run(ctx, g.Redis, r.keys, r.id, amount, binary(r.hasLease), string(policies)).StringSlice()
	if err != nil || len(result) == 0 {
		return r.Audit("settlement_unavailable", nil)
	}
	if result[0] == "missing" && r.uncertain {
		return r.Audit("bypassed", nil)
	}
	audit := r.Audit(result[0], result[1:])
	if amount >= 0 {
		audit.ActualNanoUSD = &amount
	}
	return audit
}

func scopeValue(scope string, a events.Attempt) string {
	switch scope {
	case "run":
		return a.Tags.RunID
	case "customer":
		return a.Tags.Customer
	case "feature":
		return a.Tags.Feature
	default:
		return a.VirtualKeyID
	}
}

func (r Request) canBound(provider string) bool {
	// Compatible providers can implement different token limits and billed features.
	if provider != "openai" && provider != "anthropic" {
		return false
	}
	if r.Background || r.CompletionWindow != "" || (len(r.ContextManagement) > 0 && string(r.ContextManagement) != "null") ||
		(len(r.Container) > 0 && string(r.Container) != "null") ||
		(r.Speed != "" && r.Speed != "standard") || (r.Geography != "" && r.Geography != "global") {
		return false
	}
	for _, modality := range r.Modalities {
		if modality != "text" {
			return false
		}
	}
	for _, tool := range r.Tools {
		if provider == "anthropic" {
			if tool.Type != "" && tool.Type != "custom" {
				return false
			}
		} else if tool.Type != "function" && tool.Type != "custom" {
			return false
		}
	}
	return true
}

func (r Request) output(endpoint string) (int64, int64) {
	switch endpoint {
	case "/v1/chat/completions":
		choices := int64(1)
		if r.Choices != nil {
			choices = *r.Choices
		}
		return max(r.CompletionCap, r.MaxTokens), choices
	case "/v1/messages":
		return r.MaxTokens, 1
	default:
		return r.OutputCap, 1
	}
}

func stricter(current, proposed int) int {
	if proposed > 0 && (current == 0 || proposed < current) {
		return proposed
	}
	return current
}

func binary(value bool) string {
	if value {
		return "1"
	}
	return "0"
}

func digest(parts ...string) string {
	hash := sha256.New()
	for _, part := range parts {
		fmt.Fprint(hash, strconv.Itoa(len(part)), ":", part)
	}
	return hex.EncodeToString(hash.Sum(nil))
}

func fingerprint(key []byte, attempt events.Attempt, raw []byte) string {
	var request map[string]json.RawMessage
	_ = json.Unmarshal(raw, &request)
	hash := hmac.New(sha256.New, key)
	fmt.Fprint(hash, attempt.Provider, ":", attempt.Endpoint, ":", attempt.RequestedModel)
	for _, field := range []string{"messages", "input", "instructions", "system", "tools", "previous_response_id", "conversation", "prompt"} {
		if value, ok := request[field]; ok {
			var decoded any
			decoder := json.NewDecoder(bytes.NewReader(value))
			decoder.UseNumber()
			if decoder.Decode(&decoded) == nil {
				if canonical, err := json.Marshal(decoded); err == nil {
					fmt.Fprint(hash, ":", field, ":", len(canonical), ":", string(canonical))
				}
			}
		}
	}
	return hex.EncodeToString(hash.Sum(nil))
}
