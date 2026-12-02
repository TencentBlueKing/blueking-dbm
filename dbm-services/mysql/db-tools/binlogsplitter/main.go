package main

import (
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"

	"github.com/pkg/errors"
	"github.com/spf13/cobra"
)

var (
	version   = "dev"
	buildTime = "unknown"
	commitID  = "unknown"
)

var opts struct {
	rowEventMaxSize string
	inputFile       string
	resultFile      string
	base64LineLen   int
	chunkCommit     bool
	noFastPath      bool
	verbose         bool
	quiet           bool
}

var rootCmd = &cobra.Command{
	Use:   "binlogsplitter",
	Short: "split over-sized ROW binlog statements produced by mysqlbinlog",
	Long: `binlogsplitter rewrites a mysqlbinlog text stream and splits every over-sized
"BINLOG '...'" statement into several smaller ones, so that a single huge
transaction/statement can be replayed through a pipe without hitting
max_allowed_packet or OOM on the target server:

  mysqlbinlog mysql-bin.000123 | binlogsplitter --row-event-max-size 100m | mysql -h... -P... 

How it works (see mysqlbinlog-large-row-event-oom.md):
  * mysqlbinlog merges the Table_map_log_event and ALL Rows_log_event of one
    statement into a single "BINLOG '...'" literal, closed only when
    STMT_END_F is seen. A 2GB UPDATE therefore becomes one ~3.76GB SQL
    statement which mysqld has to buffer/decode in several GB-sized chunks.
  * binlogsplitter decodes the base64 payload on the fly, re-packs the rows
    events into batches of --row-event-max-size, prepends the Table_map
    event(s) to every batch, forces STMT_END_F on the last rows event of each
    batch and recomputes its CRC32 checksum.
  * Non-BINLOG lines (SET, BEGIN, COMMIT, GTID_NEXT, comments, DELIMITER) are
    passed through unchanged, so the original transaction boundaries are kept.

With --chunk-commit each emitted statement gets its own BEGIN/COMMIT, so one
huge transaction becomes many small ones. That bounds undo/row-lock/binlog-cache
usage, but gives up atomicity and requires FOREIGN_KEY_CHECKS=0.

Memory usage is bounded by --row-event-max-size, independent of the input size.`,
	Version:       fmt.Sprintf("%s (build %s, commit %s)", version, buildTime, commitID),
	SilenceUsage:  true,
	SilenceErrors: true,
	Args:          cobra.NoArgs,
	RunE:          run,
}

func init() {
	f := rootCmd.Flags()
	f.StringVarP(&opts.rowEventMaxSize, "row-event-max-size", "s", "64m",
		"max raw (decoded) size of the rows events packed into one BINLOG '...' statement, "+
			"e.g. 16m / 100m / 1g. The generated SQL text is ~1.35x bigger because of base64, "+
			"so keep it well below the target max_allowed_packet")
	f.StringVarP(&opts.inputFile, "file", "f", "", "read mysqlbinlog output from this file instead of stdin")
	f.BoolVarP(&opts.chunkCommit, "chunk-commit", "c", false,
		"wrap every emitted BINLOG '...' in its own BEGIN/COMMIT, turning one huge transaction into "+
			"many small ones. Also emits /*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, "+
			"FOREIGN_KEY_CHECKS=0*/; before the DELIMITER line (restored at the end of the stream) and "+
			"rewrites the inline foreign_key_checks=1 printed by mysqlbinlog, because the intermediate "+
			"states of the original statement become committed. WARNING: the replay is no longer atomic "+
			"- a failure in the middle leaves the already committed chunks applied")
	f.StringVarP(&opts.resultFile, "result-file", "r", "", "write to this file instead of stdout")
	f.IntVar(&opts.base64LineLen, "base64-line-length", 76, "base64 wrap width of the output")
	f.BoolVar(&opts.noFastPath, "no-fast-path", false,
		"decode and re-encode every BINLOG '...' statement, even the ones already small enough to be "+
			"copied through verbatim. Slower; only useful for debugging")
	f.BoolVarP(&opts.verbose, "verbose", "v", false, "log every split to stderr")
	f.BoolVarP(&opts.quiet, "quiet", "q", false,
		"do not append the stats summary as SQL comments at the end of the output")
	f.BoolP("help", "h", false, "help for binlogsplitter")
}

func run(_ *cobra.Command, _ []string) error {
	maxSize, err := parseSize(opts.rowEventMaxSize)
	if err != nil {
		return err
	}
	if maxSize < 4096 {
		return errors.Errorf("--row-event-max-size %s is too small, use at least 4k", opts.rowEventMaxSize)
	}
	// base64 inflates by 4/3 * 77/76 ~= 1.351; max_allowed_packet is capped at
	// 1GB in community MySQL 8.0 (sql/sys_vars.cc).
	if sqlSize := int64(float64(maxSize) * 1.351); sqlSize > 1<<30 {
		fmt.Fprintf(os.Stderr,
			"binlogsplitter: WARNING --row-event-max-size %s produces ~%dMB of SQL text per statement, "+
				"which exceeds the 1GB max_allowed_packet cap of community MySQL 8.0\n",
			opts.rowEventMaxSize, sqlSize>>20)
	}

	var in io.Reader = os.Stdin
	if opts.inputFile != "" {
		fh, err := os.Open(opts.inputFile)
		if err != nil {
			return errors.WithStack(err)
		}
		defer fh.Close()
		in = fh
	}

	var out io.Writer = os.Stdout
	if opts.resultFile != "" {
		fh, err := os.Create(opts.resultFile)
		if err != nil {
			return errors.WithStack(err)
		}
		defer fh.Close()
		out = fh
	}

	s := NewSplitter(in, out, os.Stderr, Options{
		RowEventMaxSize: maxSize,
		Base64LineLen:   opts.base64LineLen,
		ChunkCommit:     opts.chunkCommit,
		NoFastPath:      opts.noFastPath,
		Verbose:         opts.verbose,
		Progress:        !opts.quiet,
	})
	return s.Run()
}

// parseSize parses sizes like 8192, 16k, 100m, 1g, 2GB.
func parseSize(s string) (int64, error) {
	t := strings.TrimSpace(strings.ToLower(s))
	if t == "" {
		return 0, errors.New("empty size")
	}
	t = strings.TrimSuffix(t, "b")
	mul := int64(1)
	if t != "" {
		switch t[len(t)-1] {
		case 'k':
			mul, t = 1<<10, t[:len(t)-1]
		case 'm':
			mul, t = 1<<20, t[:len(t)-1]
		case 'g':
			mul, t = 1<<30, t[:len(t)-1]
		}
	}
	n, err := strconv.ParseFloat(strings.TrimSpace(t), 64)
	if err != nil {
		return 0, errors.Errorf("invalid size %q", s)
	}
	if n <= 0 {
		return 0, errors.Errorf("invalid size %q", s)
	}
	return int64(n * float64(mul)), nil
}

func main() {
	if err := rootCmd.Execute(); err != nil {
		if opts.verbose {
			fmt.Fprintf(os.Stderr, "binlogsplitter: %+v\n", err)
		} else {
			fmt.Fprintf(os.Stderr, "binlogsplitter: %v\n", err)
		}
		os.Exit(1)
	}
}
