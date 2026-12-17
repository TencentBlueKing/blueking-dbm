package merger

import (
	"fmt"
	"regexp"
	"strings"
)

type grantLevel int

const (
	levelGlobal grantLevel = iota
	levelDB
	// levelTable 表级权限, levelRoutine 存储例程级权限, 两者都不参与库级合并
	levelTable
	levelRoutine
	// levelOther 无法识别库级别的语句(角色等), 原样保留
	levelOther
)

var grantRe = regexp.MustCompile(`(?i)^\s*GRANT\s+(?P<priv>.+?)\s+ON\s+(?P<rest>.+)$`)
var grantOptionRe = regexp.MustCompile(`(?i)\bWITH\s+GRANT\s+OPTION\b`)
var grantProxyRe = regexp.MustCompile(`(?i)^\s*GRANT\s+PROXY\s+ON\s+`)
var grantToRe = regexp.MustCompile(`(?i)\s+TO\s+`)
var privNameRe = regexp.MustCompile(`^[A-Z_]+( [A-Z_]+)*$`)
var spacesRe = regexp.MustCompile(`\s+`)

// allPrivileges 是 ALL / ALL PRIVILEGES 的规范写法
const allPrivileges = "ALL PRIVILEGES"

// grantLine 是 SHOW GRANTS 输出中的一行
type grantLine struct {
	raw         string
	level       grantLevel
	dbPattern   string
	table       string
	privileges  []string
	grantOption bool
}

// isGrantLine 判断是否是 GRANT 语句行, 用于跳过粘贴进来的表格边框等内容
func isGrantLine(line string) bool {
	return grantRe.MatchString(line)
}

// parseGrantLine 解析 SHOW GRANTS 输出的一行
func parseGrantLine(line string) (g *grantLine, err error) {
	m := grantRe.FindStringSubmatch(line)
	if m == nil {
		return nil, fmt.Errorf("not a grant statement: %s", line)
	}
	g = &grantLine{raw: strings.TrimRight(line, "; \t\r\n")}

	// m[1] 权限列表, m[2] ON 之后的部分
	privileges, privErr := parsePrivileges(m[1])
	g.privileges = privileges

	rest := strings.TrimSpace(m[2])
	routine := false
	for _, kw := range []string{"TABLE", "FUNCTION", "PROCEDURE"} {
		if len(rest) > len(kw) && strings.EqualFold(rest[:len(kw)], kw) && isSpace(rest[len(kw)]) {
			routine = kw != "TABLE"
			rest = strings.TrimLeft(rest[len(kw):], " \t")
			break
		}
	}

	db, table, tail, err := parsePrivilegeLevel(rest)
	if err != nil {
		g.level = levelOther
		return g, nil
	}
	if len(tail) < 3 || !strings.EqualFold(tail[:2], "TO") || !isSpace(tail[2]) {
		g.level = levelOther
		return g, nil
	}
	g.dbPattern, g.table = db, table
	g.grantOption = grantOptionRe.MatchString(tail)

	switch {
	case routine:
		g.level = levelRoutine
	case db == "*" && table == "*":
		g.level = levelGlobal
	case table == "*":
		g.level = levelDB
		// 库级权限不会出现列级写法, 解析失败说明不是预期的输出
		if privErr != nil {
			return nil, privErr
		}
	default:
		g.level = levelTable
	}

	return g, nil
}

func isSpace(c byte) bool {
	return c == ' ' || c == '\t'
}

// parsePrivilegeLevel 解析 ON 之后的权限层级, 返回 库模式, 表名, 其后的剩余部分
func parsePrivilegeLevel(s string) (db, table, tail string, err error) {
	db, s, err = readToken(s)
	if err != nil {
		return "", "", "", err
	}
	s = strings.TrimLeft(s, " \t")
	if !strings.HasPrefix(s, ".") {
		return "", "", "", fmt.Errorf("invalid privilege level")
	}
	table, s, err = readToken(s[1:])
	if err != nil {
		return "", "", "", err
	}
	return db, table, strings.TrimLeft(s, " \t"), nil
}

// readToken 读取一个标识符: * | `...` | '...' | 裸标识符
func readToken(s string) (tok, rest string, err error) {
	s = strings.TrimLeft(s, " \t")
	if s == "" {
		return "", "", fmt.Errorf("empty privilege level")
	}
	switch s[0] {
	case '*':
		return "*", s[1:], nil
	case '`', '\'':
		q := s[0]
		var b strings.Builder
		for i := 1; i < len(s); i++ {
			if s[i] == q {
				if i+1 < len(s) && s[i+1] == q {
					b.WriteByte(q)
					i++
					continue
				}
				return b.String(), s[i+1:], nil
			}
			b.WriteByte(s[i])
		}
		return "", "", fmt.Errorf("unterminated quoted identifier in %s", s)
	default:
		i := 0
		for i < len(s) && !strings.ContainsRune(" \t.`'", rune(s[i])) {
			i++
		}
		return s[:i], s[i:], nil
	}
}

// parsePrivileges 解析权限列表, 统一成大写规范形式
func parsePrivileges(s string) (res []string, err error) {
	for _, part := range strings.Split(s, ",") {
		p := spacesRe.ReplaceAllString(strings.ToUpper(strings.TrimSpace(part)), " ")
		if p == "ALL" {
			p = allPrivileges
		}
		if !privNameRe.MatchString(p) {
			return nil, fmt.Errorf("unrecognized privilege %q", part)
		}
		res = append(res, p)
	}
	if len(res) == 0 {
		return nil, fmt.Errorf("empty privilege list")
	}
	return res, nil
}

// grantAccount 读出 GRANT 行里 TO 后面的账号, 用于校验输入是否属于同一个账号
func grantAccount(line string) (Account, error) {
	m := grantRe.FindStringSubmatch(line)
	if m == nil {
		return Account{}, fmt.Errorf("not a grant statement: %s", line)
	}
	// 只在 ON 之后找 TO, 避免库名/表名里出现 " to " 时找错位置
	to := grantToRe.FindStringIndex(m[2])
	if to == nil {
		return Account{}, fmt.Errorf("no TO clause in %s", line)
	}
	acc, _, err := readAccount(m[2][to[1]:])
	return acc, err
}

// readAccount 读取 'u'@'h' / `u`@`h` / u@h, 返回账号和其后剩余部分
func readAccount(s string) (Account, string, error) {
	user, rest, err := readAccountToken(s)
	if err != nil {
		return Account{}, "", err
	}
	if !strings.HasPrefix(rest, "@") {
		return Account{}, "", fmt.Errorf("expect @ after user in %s", s)
	}
	host, rest, err := readAccountToken(rest[1:])
	if err != nil {
		return Account{}, "", err
	}
	if user == "" || host == "" {
		return Account{}, "", fmt.Errorf("user and host are both required in %s", s)
	}
	return Account{User: user, Host: host}, rest, nil
}

// readAccountToken 读取账号里的 user / host 部分: `...` | '...' | 裸标识符
func readAccountToken(s string) (tok, rest string, err error) {
	s = strings.TrimLeft(s, " \t")
	if s == "" {
		return "", "", fmt.Errorf("empty account")
	}
	switch s[0] {
	case '`', '\'':
		q := s[0]
		var b strings.Builder
		for i := 1; i < len(s); i++ {
			if s[i] == q {
				if i+1 < len(s) && s[i+1] == q {
					b.WriteByte(q)
					i++
					continue
				}
				return b.String(), s[i+1:], nil
			}
			b.WriteByte(s[i])
		}
		return "", "", fmt.Errorf("unterminated quoted account in %s", s)
	default:
		i := 0
		for i < len(s) && !strings.ContainsRune(" \t@'`,;", rune(s[i])) {
			i++
		}
		if i == 0 {
			return "", "", fmt.Errorf("invalid account in %s", s)
		}
		return s[:i], s[i:], nil
	}
}

// Account 是一个确定的账号, 只对应 mysql.user 里的一行
type Account struct {
	User string
	Host string
}

// ParseAccount 解析 user@host, 支持 xxx@1.1.1.1 / xxx@'1.1.1.1' / 'xxx'@`1.1.1.1`
func ParseAccount(s string) (Account, error) {
	i := strings.LastIndex(s, "@")
	if i < 0 {
		return Account{}, fmt.Errorf("invalid account %q, expect user@host", s)
	}
	user, host := unquote(s[:i]), unquote(s[i+1:])
	if user == "" || host == "" {
		return Account{}, fmt.Errorf("invalid account %q, user and host are both required", s)
	}
	return Account{User: user, Host: host}, nil
}

// String 输出 SQL 里的账号写法
func (a Account) String() string {
	return fmt.Sprintf("'%s'@'%s'", escapeQuote(a.User), escapeQuote(a.Host))
}

func unquote(s string) string {
	s = strings.TrimSpace(s)
	if len(s) >= 2 {
		if (s[0] == '\'' && s[len(s)-1] == '\'') || (s[0] == '`' && s[len(s)-1] == '`') {
			return s[1 : len(s)-1]
		}
	}
	return s
}

func escapeQuote(s string) string {
	return strings.ReplaceAll(s, "'", "''")
}

// quoteIdentifier 输出反引号引用的标识符
func QuoteIdentifier(s string) string {
	return "`" + strings.ReplaceAll(s, "`", "``") + "`"
}
