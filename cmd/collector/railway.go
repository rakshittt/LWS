package main

import (
	"context"
	"errors"
	"net"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Railway terminates HTTPS. Only explicitly enabled deployments listen on
// the platform port. The collector still authenticates each feed itself.
func railwayIngress(host, port string, next http.Handler, ping func(context.Context) error) (string, http.Handler, error) {
	n, err := strconv.Atoi(port)
	if err != nil || n < 1 || n > 65535 {
		return "", nil, errors.New("PORT must be a number between 1 and 65535")
	}
	if !regexp.MustCompile("^[a-z0-9][a-z0-9.-]+[.][a-z]{2,}$").MatchString(host) {
		return "", nil, errors.New("LWS_RAILWAY_INGEST_HOST must be the lowercase public hostname without scheme, path or port")
	}
	edge := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		if r.Method == http.MethodGet && r.URL.Path == "/readyz" && r.URL.RawQuery == "" {
			ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
			defer cancel()
			if ping(ctx) != nil {
				w.WriteHeader(http.StatusServiceUnavailable)
				return
			}
			w.WriteHeader(http.StatusOK)
			return
		}
		if !strings.EqualFold(host, r.Host) || len(r.Header.Values("X-Forwarded-Proto")) != 1 ||
			r.Header.Get("X-Forwarded-Proto") != "https" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		next.ServeHTTP(w, r)
	})
	return net.JoinHostPort("0.0.0.0", strconv.Itoa(n)), edge, nil
}
