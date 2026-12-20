package srvcore

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sync"
	"time"
)

// AppState is what the manager shows for the Python app.
type AppState struct {
	State     string    `json:"state"` // stopped | starting | running | crashed
	PID       int       `json:"pid,omitempty"`
	Restarts  int       `json:"restarts"`
	Since     time.Time `json:"since"`
	LastError string    `json:"last_error,omitempty"`
	Version   string    `json:"version,omitempty"`
}

// Supervisor runs `python -m uvicorn app.main:app` and restarts it if it dies.
type Supervisor struct {
	Paths  Paths
	Python string // python.exe (Windows) / python3
	AppDir string // directory that contains the `app` package
	Port   int
	Env    func() []string
	Log    io.Writer

	mu    sync.Mutex
	state AppState
}

func (s *Supervisor) State() AppState {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.state
}

func (s *Supervisor) set(f func(*AppState)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	f(&s.state)
}

// DefaultPython finds the bundled interpreter next to the executable.
func DefaultPython(install string) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(install, "python", "python.exe")
	}
	if p := filepath.Join(install, "python", "bin", "python3"); fileExists(p) {
		return p
	}
	return "python3"
}

func fileExists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

// Run blocks until ctx is cancelled, restarting the app if it stops.
func (s *Supervisor) Run(ctx context.Context) {
	backoff := 2 * time.Second
	for ctx.Err() == nil {
		started := time.Now()
		err := s.once(ctx)
		if ctx.Err() != nil {
			break
		}
		msg := "the app stopped unexpectedly"
		if err != nil {
			msg = err.Error()
		}
		s.set(func(a *AppState) { a.State, a.LastError, a.PID, a.Since = "crashed", msg, 0, time.Now(); a.Restarts++ })
		fmt.Fprintf(s.Log, "%s [supervisor] %s; restarting in %s\n", time.Now().Format(time.RFC3339), msg, backoff)
		if time.Since(started) > 2*time.Minute {
			backoff = 2 * time.Second // it ran fine for a while: restart quickly
		}
		sleep(ctx, backoff)
		if backoff < time.Minute {
			backoff *= 2
		}
	}
	s.set(func(a *AppState) { a.State, a.PID, a.Since = "stopped", 0, time.Now() })
}

func (s *Supervisor) once(ctx context.Context) error {
	args := []string{"-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", fmt.Sprint(s.Port),
		"--proxy-headers", "--forwarded-allow-ips", "127.0.0.1", "--no-server-header", "--timeout-keep-alive", "30"}
	cmd := exec.Command(s.Python, args...)
	cmd.Dir = s.AppDir
	cmd.Env = s.Env()
	cmd.Stdout, cmd.Stderr = s.Log, s.Log
	hideWindow(cmd)
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("couldn't start Python (%s): %w", s.Python, err)
	}
	s.set(func(a *AppState) { a.State, a.PID, a.Since = "starting", cmd.Process.Pid, time.Now() })
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	go s.watchHealth(ctx, cmd.Process.Pid)
	select {
	case <-ctx.Done():
		_ = cmd.Process.Kill()
		<-done
		return nil
	case err := <-done:
		if err != nil {
			return fmt.Errorf("the app exited: %w (see flipdesk.log)", err)
		}
		return nil
	}
}

func (s *Supervisor) watchHealth(ctx context.Context, pid int) {
	cl := &http.Client{Timeout: 3 * time.Second}
	url := fmt.Sprintf("http://127.0.0.1:%d/health", s.Port)
	for i := 0; i < 240 && ctx.Err() == nil; i++ {
		if s.State().PID != pid {
			return
		}
		resp, err := cl.Get(url)
		if err == nil {
			var v struct {
				Version string `json:"version"`
			}
			_ = jsonDecode(resp.Body, &v)
			resp.Body.Close()
			if resp.StatusCode == 200 {
				s.set(func(a *AppState) {
					if a.PID == pid {
						a.State, a.Version, a.LastError = "running", v.Version, ""
					}
				})
				return
			}
		}
		sleep(ctx, time.Second)
	}
}

func sleep(ctx context.Context, d time.Duration) {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
	case <-t.C:
	}
}
