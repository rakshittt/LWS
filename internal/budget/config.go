package budget

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"time"
)

const (
	maxLuaAmount = 9_007_199_254_740_991
	callTimeout  = 10 * time.Minute
	runLifetime  = 24 * time.Hour
)

type Policy struct {
	ID          string `json:"id"`
	Project     string `json:"project_id"`
	Scope       string `json:"scope"`
	Value       string `json:"value"`
	Window      string `json:"window"`
	SoftNanoUSD int64  `json:"soft_nano_usd"`
	HardNanoUSD int64  `json:"hard_nano_usd"`
	FailClosed  bool   `json:"fail_closed"`
	Concurrent  int    `json:"max_concurrent"`
	Repeat      int    `json:"max_repeated_prompt"`
}

func LoadPolicies(path string) ([]Policy, error) {
	if path == "" {
		return nil, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, errors.New("could not read budget configuration")
	}
	var policies []Policy
	if json.Unmarshal(raw, &policies) != nil {
		return nil, errors.New("invalid budget configuration")
	}
	seen := make(map[string]bool)
	for i, p := range policies {
		validScope := p.Scope == "run" || p.Scope == "customer" || p.Scope == "feature" || p.Scope == "key"
		validWindow := p.Window == "utc_day" || p.Window == "utc_month" || (p.Window == "run" && p.Scope == "run")
		if p.ID == "" || p.Project == "" || p.Value == "" || seen[p.ID] || !validScope || !validWindow ||
			p.SoftNanoUSD < 0 || p.HardNanoUSD < 0 || p.SoftNanoUSD > maxLuaAmount || p.HardNanoUSD > maxLuaAmount ||
			(p.HardNanoUSD != 0 && p.SoftNanoUSD > p.HardNanoUSD) || p.Repeat < 0 || p.Concurrent < 0 ||
			(p.Scope != "run" && (p.Repeat != 0 || p.Concurrent != 0)) {
			return nil, fmt.Errorf("invalid budget policy at index %d", i)
		}
		seen[p.ID] = true
	}
	return policies, nil
}

type configuredWindow struct {
	ID      string `json:"id"`
	Start   string `json:"start"`
	Hard    int64  `json:"hard,string"`
	Soft    int64  `json:"soft,string"`
	Expires int64  `json:"expires"`
}

func window(kind string, at time.Time) (string, time.Time) {
	y, m, d := at.UTC().Date()
	switch kind {
	case "utc_day":
		start := time.Date(y, m, d, 0, 0, 0, 0, time.UTC)
		return start.Format(time.DateOnly), start.AddDate(0, 0, 1)
	case "utc_month":
		start := time.Date(y, m, 1, 0, 0, 0, 0, time.UTC)
		return start.Format("2006-01"), start.AddDate(0, 1, 0)
	default:
		return "run", at.Add(runLifetime)
	}
}
