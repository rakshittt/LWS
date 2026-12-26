package credentials

import (
	"crypto/sha256"
	"encoding/hex"
	"testing"
)

func TestEncryptDecryptRoundTrip(t *testing.T) {
	key := sha256.Sum256([]byte("test-credentials-key-at-least-32b"))
	blob, err := Encrypt("sk-test-secret-value", key[:])
	if err != nil {
		t.Fatal(err)
	}
	got, err := Decrypt(blob, key[:])
	if err != nil || got != "sk-test-secret-value" {
		t.Fatalf("got %q err=%v", got, err)
	}
}

func TestDigestHexStable(t *testing.T) {
	if DigestHex("lws_example") != DigestHex("lws_example") {
		t.Fatal("digest unstable")
	}
	if len(DigestHex("lws_example")) != 64 {
		t.Fatal("expected sha256 hex")
	}
}

func TestDecryptPythonCompatibleVector(t *testing.T) {
	key, err := hex.DecodeString("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
	if err != nil {
		t.Fatal(err)
	}
	// Fixed nonce ciphertext from cryptography.hazmat AESGCM (workers.admin.crypto_box layout).
	blob, err := hex.DecodeString("000102030405060708090a0bf26fb7746893477af5bbe46012dcd0a53ce162dfb7854f3099e8b4f968e557a07d3dd9576b9d4176a34a4d0dc416")
	if err != nil {
		t.Fatal(err)
	}
	got, err := Decrypt(blob, key)
	if err != nil || got != "sk-interop-secret-value-123456" {
		t.Fatalf("got %q err=%v", got, err)
	}
}
