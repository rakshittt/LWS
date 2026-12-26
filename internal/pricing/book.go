package pricing

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"go.yaml.in/yaml/v3"
)

const PicoPerUSD int64 = 1_000_000_000_000

type Usage struct {
	Input         int64 `json:"input_tokens"`
	CacheRead     int64 `json:"cached_read_tokens,omitempty"`
	CacheWrite5m  int64 `json:"cache_write_5m_tokens,omitempty"`
	CacheWrite1h  int64 `json:"cache_write_1h_tokens,omitempty"`
	CacheWrite30m int64 `json:"cache_write_30m_tokens,omitempty"`
	CacheWrite12h int64 `json:"cache_write_12h_tokens,omitempty"`
	Output        int64 `json:"output_tokens"`
	Reasoning     int64 `json:"reasoning_tokens,omitempty"`
}

type Status string

const (
	Priced           Status = "priced"
	MissingUsage     Status = "missing_usage"
	InvalidUsage     Status = "invalid_usage"
	UnsupportedUsage Status = "unsupported_usage"
	Unpriced         Status = "unpriced"
)

type Quote struct {
	PicoUSD  *int64        `json:"cost_pico_usd"`
	Status   Status        `json:"cost_status"`
	Evidence *CostEvidence `json:"cost_evidence,omitempty"`
}

type CostEvidence struct {
	LongContext bool     `json:"long_context"`
	Charges     []Charge `json:"charges"`
}

type Charge struct {
	Component           string `json:"component"`
	Tokens              int64  `json:"tokens"`
	RatePicoUSDPerToken int64  `json:"rate_pico_usd_per_token"`
	CostPicoUSD         int64  `json:"cost_pico_usd"`
}

type rates struct {
	Input         *rate `yaml:"input"`
	CacheRead     *rate `yaml:"cache_read"`
	CacheWrite5m  *rate `yaml:"cache_write_5m"`
	CacheWrite1h  *rate `yaml:"cache_write_1h"`
	CacheWrite30m *rate `yaml:"cache_write_30m"`
	CacheWrite12h *rate `yaml:"cache_write_12h"`
	Output        *rate `yaml:"output"`
}

type rate int64

var decimalRate = regexp.MustCompile(`^[0-9]+(\.[0-9]{1,6})?$`)

func (r *rate) UnmarshalYAML(node *yaml.Node) error {
	if !decimalRate.MatchString(node.Value) {
		return errors.New("rates must be nonnegative USD per million tokens with at most six decimal places")
	}
	whole, fraction, _ := strings.Cut(node.Value, ".")
	digits := whole + fraction + strings.Repeat("0", 6-len(fraction))
	value, err := strconv.ParseInt(digits, 10, 64)
	if err != nil {
		return errors.New("rate too large")
	}
	*r = rate(value)
	return nil
}

type tier struct {
	Above     int64  `yaml:"above_input_tokens"`
	Rate      rates  `yaml:"rates"`
	LongRates *rates `yaml:"long_context_rates"`
}

type model struct {
	Provider          string          `yaml:"provider"`
	IDs               []string        `yaml:"ids"`
	Source            string          `yaml:"source"`
	MaxInput          int64           `yaml:"max_input_tokens"`
	MaxOutput         int64           `yaml:"max_output_tokens"`
	AutoTierUnbounded bool            `yaml:"auto_tier_unbounded"`
	Tiers             map[string]tier `yaml:"tiers"`
}

type Book struct {
	Version       string    `yaml:"version"`
	EffectiveFrom time.Time `yaml:"effective_from"`
	Currency      string    `yaml:"currency"`
	Models        []model   `yaml:"models"`
	SHA256        string    `yaml:"-"`
	models        map[[2]string]model
}

func Load(path string) (*Book, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return Parse(raw)
}

func Parse(raw []byte) (*Book, error) {
	var book Book
	decoder := yaml.NewDecoder(bytes.NewReader(raw))
	decoder.KnownFields(true)
	if err := decoder.Decode(&book); err != nil {
		return nil, err
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		return nil, errors.New("price book must contain exactly one YAML document")
	}
	if book.Version == "" || book.EffectiveFrom.IsZero() || book.Currency != "USD" || len(book.Models) == 0 {
		return nil, errors.New("price book requires a version, effective date, USD currency and models")
	}
	book.SHA256 = fmt.Sprintf("%x", sha256.Sum256(raw))
	book.models = make(map[[2]string]model)
	for _, m := range book.Models {
		if m.Provider == "" || m.Source == "" || len(m.IDs) == 0 || m.MaxInput <= 0 || m.MaxOutput <= 0 || len(m.Tiers) == 0 {
			return nil, errors.New("each model requires IDs, token bounds, source and tiers")
		}
		for _, t := range m.Tiers {
			if t.Rate.Input == nil || t.Rate.Output == nil || (t.LongRates != nil &&
				(t.Above <= 0 || t.Above >= m.MaxInput || t.LongRates.Input == nil || t.LongRates.Output == nil)) ||
				(t.Above != 0 && t.LongRates == nil) {
				return nil, errors.New("invalid tier rates or long-context threshold")
			}
		}
		for _, id := range m.IDs {
			key := [2]string{m.Provider, id}
			if _, exists := book.models[key]; exists || id == "" {
				return nil, errors.New("empty or duplicate model ID")
			}
			book.models[key] = m
		}
	}
	return &book, nil
}

func (b *Book) Cost(provider, modelID, serviceTier string, u *Usage) Quote {
	if u == nil {
		return Quote{Status: MissingUsage}
	}
	m, ok := b.models[[2]string{provider, modelID}]
	t, tierOK := m.Tiers[serviceTier]
	if !ok || !tierOK {
		return Quote{Status: Unpriced}
	}
	r := t.Rate
	longContext := t.LongRates != nil && u.Input > t.Above
	if longContext {
		r = *t.LongRates
	}
	left := u.Input
	for _, tokens := range []int64{u.CacheRead, u.CacheWrite5m, u.CacheWrite1h, u.CacheWrite30m, u.CacheWrite12h} {
		if tokens < 0 || tokens > left {
			return Quote{Status: InvalidUsage}
		}
		left -= tokens
	}
	if left < 0 || u.Reasoning < 0 || u.Reasoning > u.Output {
		return Quote{Status: InvalidUsage}
	}
	var total int64
	var charges [7]Charge
	count := 0
	for _, component := range []struct {
		name   string
		tokens int64
		rate   *rate
	}{
		{"input", left, r.Input}, {"cache_read", u.CacheRead, r.CacheRead},
		{"cache_write_5m", u.CacheWrite5m, r.CacheWrite5m}, {"cache_write_1h", u.CacheWrite1h, r.CacheWrite1h},
		{"cache_write_30m", u.CacheWrite30m, r.CacheWrite30m}, {"cache_write_12h", u.CacheWrite12h, r.CacheWrite12h},
		{"output", u.Output, r.Output},
	} {
		if component.tokens == 0 {
			continue
		}
		if component.rate == nil {
			return Quote{Status: Unpriced}
		}
		price := int64(*component.rate)
		if price > (math.MaxInt64-total)/component.tokens {
			return Quote{Status: InvalidUsage}
		}
		cost := component.tokens * price
		charges[count] = Charge{
			Component: component.name, Tokens: component.tokens, RatePicoUSDPerToken: price, CostPicoUSD: cost,
		}
		count++
		total += cost
	}
	return Quote{
		PicoUSD: &total, Status: Priced,
		Evidence: &CostEvidence{LongContext: longContext, Charges: charges[:count:count]},
	}
}

// MaxCost returns a conservative bound for a single synchronous provider call.
func (b *Book) MaxCost(provider, modelID, serviceTier string, outputCap, choices int64, at time.Time) (int64, bool) {
	// A request can ask for lower limits, but only the provider supplies billable usage.
	m, ok := b.models[[2]string{provider, modelID}]
	_, tierOK := m.Tiers[serviceTier]
	auto := serviceTier == "auto"
	if !ok || (!auto && !tierOK) || (auto && m.AutoTierUnbounded) || serviceTier == "batch" ||
		at.Before(b.EffectiveFrom) || outputCap < 0 || choices < 1 {
		return 0, false
	}
	output := m.MaxOutput
	if outputCap > 0 {
		output = min(output, outputCap)
	}
	if output > math.MaxInt64/choices {
		return 0, false
	}
	output *= choices
	var inputRate, outputRate int64
	for name, t := range m.Tiers {
		if name == "batch" || (!auto && name != serviceTier && name != "default") {
			continue
		}
		for _, r := range []*rates{&t.Rate, t.LongRates} {
			if r == nil {
				continue
			}
			for _, component := range []*rate{r.Input, r.CacheRead, r.CacheWrite5m, r.CacheWrite1h, r.CacheWrite30m, r.CacheWrite12h} {
				if component != nil {
					inputRate = max(inputRate, int64(*component))
				}
			}
			outputRate = max(outputRate, int64(*r.Output))
		}
	}
	if inputRate > math.MaxInt64/m.MaxInput || outputRate > (math.MaxInt64-m.MaxInput*inputRate)/output {
		return 0, false
	}
	return m.MaxInput*inputRate + output*outputRate, true
}

func BudgetNanoUSD(pico int64) int64 {
	nano := pico / 1000
	if pico%1000 != 0 {
		nano++
	}
	return nano
}
