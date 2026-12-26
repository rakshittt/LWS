package credentials

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"strings"
)

// LoadKey reads LWS_CREDENTIALS_KEY: 64 hex chars, or any high-entropy secret (≥32 bytes) hashed with SHA-256.
func LoadKey() ([]byte, error) {
	raw := os.Getenv("LWS_CREDENTIALS_KEY")
	if len(raw) == 64 && isHex(raw) {
		key, err := hex.DecodeString(raw)
		if err != nil || len(key) != 32 {
			return nil, errors.New("LWS_CREDENTIALS_KEY hex decode failed")
		}
		return key, nil
	}
	if len(raw) >= 32 {
		sum := sha256.Sum256([]byte(raw))
		return sum[:], nil
	}
	return nil, errors.New("set LWS_CREDENTIALS_KEY to a 32-byte hex key or a high-entropy secret")
}

func Encrypt(plaintext string, key []byte) ([]byte, error) {
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, gcm.NonceSize())
	if _, err := io.ReadFull(rand.Reader, nonce); err != nil {
		return nil, err
	}
	return append(nonce, gcm.Seal(nil, nonce, []byte(plaintext), nil)...), nil
}

func Decrypt(blob, key []byte) (string, error) {
	if len(blob) < 13 {
		return "", errors.New("invalid ciphertext")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return "", err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return "", err
	}
	nonce, data := blob[:12], blob[12:]
	plain, err := gcm.Open(nil, nonce, data, nil)
	if err != nil {
		return "", err
	}
	return string(plain), nil
}

func Digest(secret string) [sha256.Size]byte {
	return sha256.Sum256([]byte(secret))
}

func DigestHex(secret string) string {
	sum := Digest(secret)
	return hex.EncodeToString(sum[:])
}

func isHex(value string) bool {
	for _, c := range strings.ToLower(value) {
		if !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')) {
			return false
		}
	}
	return true
}
