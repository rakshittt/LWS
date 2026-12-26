package proxy

import (
	"bytes"
	"errors"
	"io"
	"net/http"

	"lws/internal/pricing"
	"lws/internal/providers"
)

// eventReader observes data and event fields while the original bytes travel unchanged.
type eventReader struct {
	line, data []byte
	name       string
	discard    bool
	skipLF     bool
}

func (s *eventReader) feed(chunk []byte, observe func(string, []byte)) {
	for len(chunk) > 0 {
		if s.skipLF {
			s.skipLF = false
			if chunk[0] == '\n' {
				chunk = chunk[1:]
				continue
			}
		}
		index := bytes.IndexAny(chunk, "\r\n")
		if index < 0 {
			s.appendLine(chunk)
			return
		}
		s.appendLine(chunk[:index])
		s.skipLF = chunk[index] == '\r'
		chunk = chunk[index+1:]
		s.finishLine(observe)
	}
}

func (s *eventReader) appendLine(data []byte) {
	if len(data)+len(s.line)+len(s.data) > inspectionLimit {
		s.line = s.line[:0]
		s.discard = true
	}
	if !s.discard {
		s.line = append(s.line, data...)
	}
	// Keep a placeholder until the end of an oversized line.
	if s.discard && len(data) > 0 && len(s.line) == 0 {
		s.line = append(s.line, 0)
	}
}

func (s *eventReader) finishLine(observe func(string, []byte)) {
	if len(s.line) == 0 {
		if !s.discard && len(s.data) > 0 {
			observe(s.name, s.data[:len(s.data)-1])
		}
		s.data = s.data[:0]
		s.name = ""
		s.discard = false
		return
	}
	if !s.discard {
		field, value, _ := bytes.Cut(s.line, []byte(":"))
		value = bytes.TrimPrefix(value, []byte(" "))
		switch string(field) {
		case "event":
			s.name = string(value)
		case "data":
			s.data = append(s.data, value...)
			s.data = append(s.data, '\n')
		}
	}
	s.line = s.line[:0]
}

type streamObserver interface {
	Event(string, []byte)
	Result() providers.Observation
	Complete() bool
}

func relayStream(w http.ResponseWriter, body io.Reader, observer streamObserver) (providers.Observation, error) {
	controller := http.NewResponseController(w)
	var parser eventReader
	buffer := make([]byte, 16<<10)
	for {
		n, err := body.Read(buffer)
		if n > 0 {
			received := buffer[:n]
			_, writeErr := w.Write(received)
			if writeErr == nil {
				writeErr = controller.Flush()
			}
			parser.feed(received, observer.Event)
			if writeErr != nil {
				return observer.Result(), writeErr
			}
		}
		if err != nil {
			result := observer.Result()
			if errors.Is(err, io.EOF) {
				if observer.Complete() {
					return result, nil
				}
				return result, io.ErrUnexpectedEOF
			}
			return result, err
		}
	}
}

func hasObservation(o providers.Observation) bool {
	return o.Usage != nil || (o.Issue != "" && o.Issue != pricing.MissingUsage)
}
