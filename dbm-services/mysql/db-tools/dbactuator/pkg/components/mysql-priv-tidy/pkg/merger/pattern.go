package merger

import (
	"sort"
	"strconv"
	"strings"
)

// likePattern 是 mysql.db.Db 风格的库模式: % 匹配任意长度串, _ 匹配单个字符
type likePattern struct {
	pat []rune
}

// state 是 NFA 位置的集合(有序去重), 位置 i 表示下一个待匹配字符是 pat[i]
type state []int

func newLikePattern(s string) *likePattern {
	return &likePattern{pat: []rune(s)}
}

func normalize(s state) state {
	if len(s) == 0 {
		return nil
	}
	sort.Ints(s)
	out := make(state, 0, len(s))
	for _, v := range s {
		if len(out) == 0 || out[len(out)-1] != v {
			out = append(out, v)
		}
	}
	return out
}

func (s state) key() string {
	if len(s) == 0 {
		return ""
	}
	var b strings.Builder
	for _, v := range s {
		b.WriteString(strconv.Itoa(v))
		b.WriteByte(',')
	}
	return b.String()
}

// close 经过 % 零宽前进, 得到等价的状态闭包
func (p *likePattern) close(s state) state {
	for i := 0; i < len(s); i++ {
		for pos := s[i]; pos < len(p.pat) && p.pat[pos] == '%'; pos++ {
			s = append(s, pos+1)
		}
	}
	return normalize(s)
}

func (p *likePattern) start() state {
	return p.close(state{0})
}

// step 输入一个字符后的下一个状态, nil 表示已无路可走
func (p *likePattern) step(s state, ch rune) state {
	var next state
	for _, pos := range s {
		if pos == len(p.pat) {
			continue
		}
		// % 消费一个字符后停在原地, 之后再由 close 决定是否越过它
		if c := p.pat[pos]; c == '%' {
			next = append(next, pos)
		} else if c == '_' || c == ch {
			next = append(next, pos+1)
		}
	}
	return p.close(next)
}

func (p *likePattern) accepts(s state) bool {
	return len(s) > 0 && s[len(s)-1] == len(p.pat)
}

// likeMatch 判断具体库名 s 是否被模式 pattern 覆盖
func likeMatch(pattern, s string) bool {
	p := newLikePattern(pattern)
	state := p.start()
	for _, ch := range s {
		state = p.step(state, ch)
	}
	return p.accepts(state)
}

// relation 描述两个库模式的覆盖关系, 并给出能体现差异的示例库名
type relation struct {
	// onlyA 存在被 a 覆盖但不被 b 覆盖的库
	onlyA bool
	// onlyB 存在被 b 覆盖但不被 a 覆盖的库
	onlyB bool
	// both 存在同时被 a b 覆盖的库
	both bool

	witnessOnlyA string
	witnessOnlyB string
	witnessBoth  string
}

// comparePatterns 判断库模式 a(已有权限) 与 b(目标模式) 的覆盖关系
func comparePatterns(a, b string) relation {
	pa, pb := newLikePattern(a), newLikePattern(b)

	symbols := map[rune]struct{}{}
	for _, r := range append(append([]rune{}, pa.pat...), pb.pat...) {
		if r != '%' && r != '_' {
			symbols[r] = struct{}{}
		}
	}
	// 不在两个模式里出现的字符行为完全一致, 用一个代表字符即可.
	// 优先选可打印字符, 让错误信息里给出的示例库名可读
	var other rune
	for _, r := range append([]rune("xqwz0987"), rune(1)) {
		if r != '%' && r != '_' {
			if _, ok := symbols[r]; !ok {
				other = r
				break
			}
		}
	}
	if other == 0 {
		for r := rune(1); ; r++ {
			if r != '%' && r != '_' {
				if _, ok := symbols[r]; !ok {
					other = r
					break
				}
			}
		}
	}

	type node struct {
		a, b   state
		parent int
		ch     rune
	}
	nodes := []node{{a: pa.start(), b: pb.start(), parent: -1}}
	visited := map[string]bool{nodes[0].a.key() + "|" + nodes[0].b.key(): true}

	witness := func(i int) string {
		var chars []rune
		for ; nodes[i].parent >= 0; i = nodes[i].parent {
			chars = append(chars, nodes[i].ch)
		}
		for l, r := 0, len(chars)-1; l < r; l, r = l+1, r-1 {
			chars[l], chars[r] = chars[r], chars[l]
		}
		return string(chars)
	}

	// witness 优先取非空且可打印的示例库名; BFS 起点常常就是空串, 直接展示会让人困惑
	printable := func(s string) bool {
		for _, r := range s {
			if r < 0x20 || r == 0x7f {
				return false
			}
		}
		return true
	}
	prefer := func(old, next string) string {
		if old != "" && printable(old) {
			return old
		}
		if printable(next) {
			return next
		}
		return old
	}

	var res relation
	for i := 0; i < len(nodes); i++ {
		accA, accB := pa.accepts(nodes[i].a), pb.accepts(nodes[i].b)
		w := witness(i)
		switch {
		case accA && accB:
			res.both = true
			if better := prefer(res.witnessBoth, w); better != "" && better != res.witnessBoth {
				res.witnessBoth = better
			}
		case accA:
			res.onlyA = true
			if better := prefer(res.witnessOnlyA, w); better != "" && better != res.witnessOnlyA {
				res.witnessOnlyA = better
			}
		case accB:
			res.onlyB = true
			if better := prefer(res.witnessOnlyB, w); better != "" && better != res.witnessOnlyB {
				res.witnessOnlyB = better
			}
		}

		for _, r := range append(sortedRunes(symbols), other) {
			na, nb := pa.step(nodes[i].a, r), pb.step(nodes[i].b, r)
			if na == nil && nb == nil {
				continue
			}
			key := na.key() + "|" + nb.key()
			if visited[key] {
				continue
			}
			visited[key] = true
			nodes = append(nodes, node{a: na, b: nb, parent: i, ch: r})
		}
	}

	return res
}

func sortedRunes(m map[rune]struct{}) []rune {
	out := make([]rune, 0, len(m))
	for r := range m {
		out = append(out, r)
	}
	sort.Slice(out, func(i, j int) bool { return out[i] < out[j] })
	return out
}
