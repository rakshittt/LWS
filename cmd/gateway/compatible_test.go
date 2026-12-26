package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLoadCompatibleRoutes(t *testing.T) {
	for _, test := range []struct {
		name, config string
		valid        bool
	}{
		{"provider prefix", `[{"id":"gemini","base_url":"https://example.test/v1beta/openai","api_key_env":"VENDOR_KEY"}]`, true},
		{"local keyless", `[{"id":"local","base_url":"http://127.0.0.1:11434/v1"}]`, true},
		{"duplicate route", `[{"id":"local","base_url":"https://example.test"},{"id":"local","base_url":"https://example.test"}]`, false},
		{"inline credential", `[{"id":"local","base_url":"https://secret@example.test"}]`, false},
		{"missing credential", `[{"id":"local","base_url":"https://example.test","api_key_env":"MISSING"}]`, false},
		{"remote plaintext credential", `[{"id":"local","base_url":"http://example.test","api_key_env":"VENDOR_KEY"}]`, false},
		{"native alias", `[{"id":"openai","base_url":"https://example.test"}]`, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "providers.json")
			if err := os.WriteFile(path, []byte(test.config), 0o600); err != nil {
				t.Fatal(err)
			}
			routes, err := loadCompatibleRoutes(path, func(key string) (string, bool) { return "fixture", key == "VENDOR_KEY" })
			if test.valid != (err == nil) || (test.valid && len(routes) != 1) {
				t.Fatalf("valid = %v, loaded %v routes, got %v", test.valid, len(routes), err)
			}
		})
	}
}
