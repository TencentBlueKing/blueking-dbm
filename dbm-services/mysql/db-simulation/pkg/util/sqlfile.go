package util

import (
	"fmt"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

// ValidateSQLFileName accepts a single filename, not a filesystem path.
func ValidateSQLFileName(name string) error {
	if name == "" || name == "." || name == ".." || !utf8.ValidString(name) ||
		strings.ContainsAny(name, `/\?#%`) || strings.IndexFunc(name, unicode.IsControl) >= 0 {
		return fmt.Errorf("invalid SQL filename %q: expected a single filename without control or URL special characters", name)
	}
	return nil
}

// ValidateBkRepoPath accepts a bkrepo directory path, not a local filesystem path.
// It rejects dot/traversal segments, backslashes, URL query/fragment/percent characters, control characters and invalid UTF-8.
func ValidateBkRepoPath(repoPath string) error {
	if repoPath == "" || strings.Trim(repoPath, "/") == "" || !utf8.ValidString(repoPath) ||
		strings.ContainsAny(repoPath, `\?#%`) || strings.IndexFunc(repoPath, unicode.IsControl) >= 0 {
		return fmt.Errorf("invalid bkrepo path %q: expected a non-empty UTF-8 path without control or URL special characters", repoPath)
	}
	for _, segment := range strings.Split(repoPath, "/") {
		if segment == "." || segment == ".." {
			return fmt.Errorf("invalid bkrepo path %q: dot or traversal segment is forbidden", repoPath)
		}
	}
	return nil
}

// SQLFilePath resolves a filename inside a non-empty working directory.
func SQLFilePath(dir, name string) (string, error) {
	if err := ValidateSQLFileName(name); err != nil {
		return "", err
	}
	if dir == "" {
		return "", fmt.Errorf("SQL working directory is empty")
	}
	base, err := filepath.Abs(dir)
	if err != nil {
		return "", err
	}
	filePath := filepath.Join(base, name)
	rel, err := filepath.Rel(base, filePath)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) || filepath.IsAbs(rel) {
		return "", fmt.Errorf("SQL filename %q is outside the working directory", name)
	}
	return filePath, nil
}
