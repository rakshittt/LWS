package events

import (
	"time"

	"lws/internal/attribution"
	"lws/internal/pricing"
)

type Attempt struct {
	SchemaVersion   int              `json:"schema_version"`
	AttemptID       string           `json:"attempt_id"`
	RequestID       string           `json:"request_id"`
	ProjectID       string           `json:"project_id"`
	VirtualKeyID    string           `json:"virtual_key_id,omitempty"`
	Tags            attribution.Tags `json:"tags"`
	Provider        string           `json:"provider"`
	ProviderAccount string           `json:"provider_account"`
	ProviderID      string           `json:"provider_request_id,omitempty"`
	Endpoint        string           `json:"endpoint"`
	RequestedModel  string           `json:"requested_model"`
	ServedModel     string           `json:"served_model,omitempty"`
	ServiceTier     string           `json:"service_tier,omitempty"`
	Stream          bool             `json:"stream"`
	StartedAt       time.Time        `json:"started_at"`
	FinishedAt      time.Time        `json:"finished_at"`
	TTFBMicros      *int64           `json:"ttfb_us,omitempty"`
	Status          string           `json:"status"`
	HTTPStatus      int              `json:"http_status,omitempty"`
	Usage           *pricing.Usage   `json:"usage,omitempty"`
	PriceVersion    string           `json:"price_version"`
	PriceSHA256     string           `json:"price_sha256"`
	Reservation     *Reservation     `json:"reservation,omitempty"`
	pricing.Quote
}

type Sink func(Attempt)

type BudgetWindow struct {
	BudgetID string `json:"budget_id"`
	Window   string `json:"window"`
}

type Reservation struct {
	ID              string         `json:"id"`
	State           string         `json:"state"`
	ReservedNanoUSD int64          `json:"reserved_nano_usd"`
	ActualNanoUSD   *int64         `json:"actual_nano_usd"`
	Windows         []BudgetWindow `json:"windows"`
	SoftBudgets     []string       `json:"soft_budgets,omitempty"`
}
