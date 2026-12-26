package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"regexp"
	"strings"
	"unicode"

	"lws/internal/proxy"
)

var (
	routeID = regexp.MustCompile(`^[a-z][a-z0-9-]{0,47}$`)
	keyEnv  = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)
)

type compatibleRoute struct {
	ID                 string `json:"id"`
	BaseURL            string `json:"base_url"`
	APIKeyEnv          string `json:"api_key_env"`
	Account            string `json:"account"`
	RequestStreamUsage bool   `json:"request_stream_usage"`
	StandardUsageRates bool   `json:"standard_usage_rates"`
}

func loadCompatibleRoutes(path string, lookup func(string) (string, bool)) (map[string]proxy.CompatibleUpstream, error) {
	if path == "" {
		return nil, nil
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, errors.New("could not open the compatible provider routes file")
	}
	defer file.Close()
	data := json.NewDecoder(file)
	data.DisallowUnknownFields()
	var routes []compatibleRoute
	if err := data.Decode(&routes); err != nil || routes == nil {
		return nil, errors.New("compatible provider routes must be a JSON array")
	}
	if err := data.Decode(new(any)); err != io.EOF {
		return nil, errors.New("compatible provider routes must contain one JSON document")
	}
	result := make(map[string]proxy.CompatibleUpstream, len(routes))
	for _, route := range routes {
		if !routeID.MatchString(route.ID) || route.ID == "openai" || route.ID == "anthropic" || route.ID == "all" {
			return nil, errors.New("compatible provider route ID is invalid or reserved")
		}
		if _, exists := result[route.ID]; exists {
			return nil, fmt.Errorf("duplicate compatible provider route %s", route.ID)
		}
		origin, err := url.Parse(route.BaseURL)
		if err != nil || origin.Hostname() == "" || origin.User != nil || origin.RawQuery != "" ||
			origin.ForceQuery || origin.Fragment != "" || origin.RawPath != "" ||
			(origin.Scheme != "http" && origin.Scheme != "https") {
			return nil, fmt.Errorf("invalid base URL for compatible provider %s", route.ID)
		}
		var apiKey string
		if route.APIKeyEnv != "" {
			if !keyEnv.MatchString(route.APIKeyEnv) {
				return nil, fmt.Errorf("invalid API key environment name for compatible provider %s", route.ID)
			}
			var present bool
			apiKey, present = lookup(route.APIKeyEnv)
			if !present || strings.TrimSpace(apiKey) == "" || strings.IndexFunc(apiKey, unicode.IsControl) >= 0 {
				return nil, fmt.Errorf("missing or invalid API key for compatible provider %s", route.ID)
			}
			host := origin.Hostname()
			if origin.Scheme != "https" && host != "localhost" && !net.ParseIP(host).IsLoopback() {
				return nil, fmt.Errorf("compatible provider %s requires HTTPS for remote credentials", route.ID)
			}
		}
		if len(route.Account) > 512 || strings.IndexFunc(route.Account, unicode.IsControl) >= 0 {
			return nil, fmt.Errorf("invalid account label for compatible provider %s", route.ID)
		}
		account := route.Account
		if account == "" {
			account = "default"
		}
		result[route.ID] = proxy.CompatibleUpstream{
			Upstream:           proxy.Upstream{Origin: origin, APIKey: apiKey, Account: account},
			RequestStreamUsage: route.RequestStreamUsage,
			StandardUsageRates: route.StandardUsageRates,
		}
	}
	return result, nil
}
