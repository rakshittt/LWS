package events

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
)

const spoolCapacity = 64 << 20

type spoolEntry struct {
	path string
	size int64
}

type spool struct {
	dir     string
	size    int64
	entries []spoolEntry
}

func openSpool(dir string) (*spool, error) {
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return nil, errors.New("spool must be a private directory")
	}
	s := &spool{dir: dir}
	files, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	for _, file := range files {
		if file.Type().IsRegular() && strings.HasPrefix(file.Name(), "attempt-") {
			if !strings.HasSuffix(file.Name(), ".json") {
				// A previous process stopped before atomically committing this buffer file.
				if err := os.Remove(filepath.Join(dir, file.Name())); err != nil {
					return nil, err
				}
				continue
			}
			info, err := file.Info()
			if err != nil {
				return nil, err
			}
			s.entries = append(s.entries, spoolEntry{filepath.Join(dir, file.Name()), info.Size()})
			s.size += info.Size()
		}
	}
	return s, nil
}

func (s *spool) put(raw []byte) error {
	n := int64(len(raw))
	if s.size+n > spoolCapacity {
		return errors.New("metadata spool is full")
	}
	file, err := os.CreateTemp(s.dir, "attempt-*")
	if err != nil {
		return err
	}
	tmp := file.Name()
	defer os.Remove(tmp)
	_, writeErr := file.Write(raw)
	syncErr := file.Sync()
	closeErr := file.Close()
	if err := errors.Join(writeErr, syncErr, closeErr); err != nil {
		return err
	}
	final := tmp + ".json"
	if err := os.Rename(tmp, final); err != nil {
		return err
	}
	s.entries = append(s.entries, spoolEntry{final, n})
	s.size += n
	return nil
}

func (s *spool) peek() ([]byte, error) {
	return os.ReadFile(s.entries[0].path)
}

func (s *spool) removeFirst() error {
	head := s.entries[0]
	if err := os.Remove(head.path); err != nil && !os.IsNotExist(err) {
		return err
	}
	s.size -= head.size
	s.entries = s.entries[1:]
	return nil
}
