/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package shell

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/spf13/cobra"
)

func TestSplitLine(t *testing.T) {
	t.Parallel()

	for line, want := range map[string][]string{
		"":                                  nil,
		"   ":                               nil,
		"# comment":                         nil,
		"  # indented comment":              nil,
		"status --ip 127.0.0.1 --port 3306": {"status", "--ip", "127.0.0.1", "--port", "3306"},
		`switch-queue --start "2026-01-02T00:00:00+08:00"`: {"switch-queue", "--start",
			"2026-01-02T00:00:00+08:00"},
		`echo 'a b' c\ d`: {"echo", "a b", "c d"},
	} {
		got, err := SplitLine(line)
		if err != nil {
			t.Fatalf("SplitLine(%q) failed: %v", line, err)
		}

		if !reflect.DeepEqual(got, want) {
			t.Errorf("SplitLine(%q) = %#v, want %#v", line, got, want)
		}
	}

	if _, err := SplitLine(`echo "unterminated`); err == nil {
		t.Fatal("unterminated quote must fail")
	}
}

// echoFactory builds a tree whose "echo" prints its args and "fail" returns an error.
func echoFactory() *cobra.Command {
	root := &cobra.Command{Use: "test", SilenceUsage: true, SilenceErrors: true}
	root.AddCommand(&cobra.Command{
		Use: "echo",
		RunE: func(cmd *cobra.Command, args []string) error {
			_, err := fmt.Fprintln(cmd.OutOrStdout(), strings.Join(args, "|"))
			return err
		},
	}, &cobra.Command{
		Use:  "fail",
		RunE: func(*cobra.Command, []string) error { return errors.New("boom") },
	})

	return root
}

func TestRunPipeContinuesAfterFailure(t *testing.T) {
	t.Parallel()

	input := "echo a\n\n# skip\nfail\necho 'b c'\nbogus-cmd\necho \"unterminated\n"

	var out, errOut bytes.Buffer
	err := RunPipe(context.Background(), strings.NewReader(input), &out, &errOut, echoFactory)
	if !errors.Is(err, ErrLinesFailed) {
		t.Fatalf("err: %v, want ErrLinesFailed", err)
	}

	if out.String() != "a\nb c\n" {
		t.Fatalf("stdout = %q", out.String())
	}

	for _, want := range []string{"line: 4, errmsg: boom", "line: 6, errmsg:", "line: 7, errmsg:"} {
		if !strings.Contains(errOut.String(), want) {
			t.Errorf("stderr missing %q: %q", want, errOut.String())
		}
	}
}

func TestRunPipeAllSucceed(t *testing.T) {
	t.Parallel()

	var out bytes.Buffer
	if err := RunPipe(context.Background(), strings.NewReader("echo x\necho y\n"), &out, &bytes.Buffer{},
		echoFactory); err != nil {
		t.Fatalf("RunPipe failed: %v", err)
	}

	if out.String() != "x\ny\n" {
		t.Fatalf("stdout = %q", out.String())
	}
}

func TestRunPipeStopsOnCancel(t *testing.T) {
	t.Parallel()

	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	var out bytes.Buffer
	if err := RunPipe(ctx, strings.NewReader("echo x\n"), &out, &bytes.Buffer{}, echoFactory); err == nil {
		t.Fatal("canceled context must stop the pipe")
	}

	if out.Len() != 0 {
		t.Fatalf("no line may run after cancel, stdout: %q", out.String())
	}
}

func TestPrepareHistoryFilePermission(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)

	existing := filepath.Join(home, historyFileName)
	if err := os.WriteFile(existing, []byte("servers\n"), 0o644); err != nil {
		t.Fatalf("seed history failed: %v", err)
	}

	path, err := prepareHistoryFile()
	if err != nil {
		t.Fatalf("prepareHistoryFile failed: %v", err)
	}

	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("stat failed: %v", err)
	}

	if path != existing || info.Mode().Perm() != historyFileMode {
		t.Fatalf("history path: %s, mode: %o, want %s with %o", path, info.Mode().Perm(), existing,
			historyFileMode)
	}

	data, _ := os.ReadFile(path)
	if string(data) != "servers\n" {
		t.Fatal("existing history must be kept")
	}
}
