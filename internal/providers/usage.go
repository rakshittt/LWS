package providers

import "lws/internal/pricing"

type Observation struct {
	Model string
	Tier  string
	Usage *pricing.Usage
	Issue pricing.Status
}
