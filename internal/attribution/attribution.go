package attribution

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
)

const Unattributed = "unattributed"

type Tags struct {
	Customer string `json:"customer"`
	Feature  string `json:"feature"`
	Team     string `json:"team"`
	RunID    string `json:"run_id"`
	Env      string `json:"env"`
}

type Key struct {
	ID        string `json:"id"`
	ProjectID string `json:"project_id"`
}

type Keys map[[sha256.Size]byte]Key

// Lookup resolves an API key that is not present in the static map (e.g. DB-backed SaaS keys).
type Lookup func(token string) (Key, bool)

func LoadKeys(raw, devKey string) (Keys, error) {
	return loadKeys(raw, devKey, false)
}

// LoadKeysOptional allows an empty static map when a dynamic lookup will authenticate SaaS keys.
func LoadKeysOptional(raw, devKey string, allowEmpty bool) (Keys, error) {
	return loadKeys(raw, devKey, allowEmpty)
}

func loadKeys(raw, devKey string, allowEmpty bool) (Keys, error) {
	var configs []struct {
		Key
		Digest string `json:"sha256"`
	}
	if raw != "" && json.Unmarshal([]byte(raw), &configs) != nil {
		return nil, errors.New("invalid GW_KEYS_JSON")
	}
	keys := make(Keys)
	ids := make(map[Key]bool)
	for _, config := range configs {
		var digest [sha256.Size]byte
		decoded, err := hex.DecodeString(config.Digest)
		if err != nil || len(decoded) != sha256.Size || !validTag(config.ID) || !validTag(config.ProjectID) {
			return nil, errors.New("invalid gateway key configuration")
		}
		copy(digest[:], decoded)
		if _, ok := keys[digest]; ok || ids[config.Key] {
			return nil, errors.New("duplicate gateway key configuration")
		}
		keys[digest] = config.Key
		ids[config.Key] = true
	}
	if devKey != "" {
		digest := sha256.Sum256([]byte(devKey))
		key := Key{ID: "local", ProjectID: "local"}
		if _, ok := keys[digest]; ok || ids[key] {
			return nil, errors.New("duplicate local gateway key")
		}
		keys[digest] = key
	}
	if len(keys) == 0 && !allowEmpty {
		return nil, errors.New("set GW_KEYS_JSON or GW_API_KEY")
	}
	return keys, nil
}

func BearerToken(header http.Header, anthropic bool) string {
	token := header.Get("X-Api-Key")
	if token == "" || !anthropic {
		scheme, value, _ := strings.Cut(header.Get("Authorization"), " ")
		if !strings.EqualFold(scheme, "Bearer") {
			return ""
		}
		token = value
	}
	if token == "" || len(token) > 1024 {
		return ""
	}
	return token
}

func (k Keys) Authenticate(header http.Header, anthropic bool) (Key, bool) {
	return k.AuthenticateWithLookup(header, anthropic, nil)
}

func (k Keys) AuthenticateWithLookup(header http.Header, anthropic bool, lookup Lookup) (Key, bool) {
	token := BearerToken(header, anthropic)
	if token == "" {
		return Key{}, false
	}
	if key, found := k[sha256.Sum256([]byte(token))]; found {
		return key, true
	}
	if lookup != nil {
		return lookup(token)
	}
	return Key{}, false
}

func ReadTags(header http.Header) (Tags, error) {
	var tags Tags
	fields := []struct {
		name  string
		value *string
	}{
		{"X-Gw-Customer", &tags.Customer}, {"X-Gw-Feature", &tags.Feature},
		{"X-Gw-Team", &tags.Team}, {"X-Gw-Run-Id", &tags.RunID}, {"X-Gw-Env", &tags.Env},
	}
	for _, field := range fields {
		values := header.Values(field.name)
		switch {
		case len(values) == 0:
			*field.value = Unattributed
		case len(values) == 1 && validTag(values[0]):
			*field.value = values[0]
		default:
			return Tags{}, errors.New("invalid attribution header")
		}
	}
	return tags, nil
}

func validTag(value string) bool {
	if len(value) == 0 || len(value) > 128 {
		return false
	}
	for _, c := range value {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' ||
			c >= '0' && c <= '9' || strings.ContainsRune("._:@-/", c)) {
			return false
		}
	}
	return true
}

// Redact pseudonymizes attributable values before they enter the ledger.
func (t Tags) Redact(key []byte) Tags {
	if len(key) == 0 {
		return t
	}
	for _, value := range []*string{&t.Customer, &t.Feature, &t.Team, &t.RunID, &t.Env} {
		if *value != Unattributed {
			hash := hmac.New(sha256.New, key)
			_, _ = hash.Write([]byte(*value))
			*value = "hmac:" + hex.EncodeToString(hash.Sum(nil))
		}
	}
	return t
}
