// Package prices makes the checked-in default rates available to binary-only deployments.
package prices

import _ "embed"

//go:embed v0.1.yaml
var DefaultYAML string
