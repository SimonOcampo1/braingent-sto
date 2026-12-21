package ui

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"

	"github.com/SimonOcampo1/braingent-sto/tui/internal/sto"
)

func loadedModel(t *testing.T) Model {
	t.Helper()
	st := &sto.Status{State: "pending", Up: 3, Phrase: "3 to send", Machine: "pc",
		Labels: map[string]string{"act_sync": "Sync", "tui_memories": "Memories", "tui_n_chats": "{n} chats",
			"k_keep": "keep full chat"}}
	st.Parts.Up = []string{"3 memories"}
	chats := &sto.Chats{Rows: []sto.Chat{
		{ID: "1", Title: "first", Project: "p", Mtime: 2, State: "local"},
		{ID: "2", Title: "second", Project: "p", Mtime: 1, State: "repo"},
	}}
	var m tea.Model = New(sto.Client{}, "/")
	for _, msg := range []tea.Msg{tea.WindowSizeMsg{Width: 120, Height: 30}, loaded{"status", st, nil}, loaded{"chats", chats, nil}} {
		m, _ = m.Update(msg)
	}
	return m.(Model)
}

// click renders m, finds text on screen (on a line that also holds near,
// when given) and clicks its first cell.
func click(t *testing.T, m Model, text string, near ...string) Model {
	t.Helper()
	for y, l := range strings.Split(ansi.Strip(m.View().Content), "\n") {
		if i := strings.Index(l, text); i >= 0 && (len(near) == 0 || strings.Contains(l, near[0])) {
			next, _ := m.Update(tea.MouseClickMsg{X: ansi.StringWidth(l[:i]), Y: y})
			return next.(Model)
		}
	}
	t.Fatalf("%q is not on screen", text)
	return m
}

func TestClicksLandOnWhatTheScreenShows(t *testing.T) {
	m := loadedModel(t)
	if m = click(t, m, "Memories"); m.tab != tMemories {
		t.Fatalf("tab = %d after clicking Memories", m.tab)
	}
	m.tab = tChats
	if m = click(t, m, "second"); m.selected().id != "2" {
		t.Fatalf("selected %v after clicking its row", m.selected())
	}
	if m = click(t, m, "Sync "); !m.confirm {
		t.Fatal("clicking Sync opens the summary")
	}
	if m = click(t, m, "Sync", "tui_confirm"); m.confirm || m.busy == "" {
		t.Fatalf("confirm = %v, busy = %q: the popup's button runs the sync", m.confirm, m.busy)
	}
}

func press(m Model, keys ...string) (Model, tea.Cmd) {
	var cmd tea.Cmd
	for _, k := range keys {
		var next tea.Model
		r := []rune(k)
		key := tea.KeyPressMsg{Text: k}
		switch k {
		case "enter":
			key = tea.KeyPressMsg{Code: tea.KeyEnter}
		case "esc":
			key = tea.KeyPressMsg{Code: tea.KeyEscape}
		default:
			key.Code = r[0]
		}
		next, cmd = m.Update(key)
		m = next.(Model)
	}
	return m, cmd
}

func TestSearchJumpsToTheHitInItsTab(t *testing.T) {
	m := loadedModel(t)
	m.items[tMemories] = []item{{kind: "memory", id: "p/pc/s", title: "s", group: "p"}, {kind: "memory", id: "p/pc/z", title: "z", group: "p"}}
	m.rebuild(tMemories)
	m, cmd := press(m, "/", "z", "e", "enter")
	if m.query != "ze" || cmd == nil || !m.searching || m.typing {
		t.Fatalf("query = %q, searching = %v, typing = %v", m.query, m.searching, m.typing)
	}
	next, _ := m.Update(searched{seq: m.seq, v: &sto.Search{Hits: []sto.Hit{
		{Kind: "memory", Label: "z", Ref: map[string]any{"project": "p", "machine": "pc", "slug": "z"}}}}})
	m, _ = press(next.(Model), "enter")
	if m.searching || m.tab != tMemories || m.selected().id != "p/pc/z" {
		t.Fatalf("tab = %d, searching = %v, selected = %+v", m.tab, m.searching, m.selected())
	}
}

func TestEnterReadsAChatAndEscGoesBack(t *testing.T) {
	m, cmd := press(loadedModel(t), "enter")
	if m.read == nil || cmd == nil {
		t.Fatal("enter on a chat opens the reader and loads it")
	}
	next, _ := m.Update(loaded{"detail", &sto.Detail{Title: "first", Markdown: "# Hello reader"}, nil})
	m = next.(Model)
	if !strings.Contains(ansi.Strip(m.View().Content), "Hello reader") {
		t.Fatal("the reader shows the markdown")
	}
	if m, _ = press(m, "esc"); m.read != nil {
		t.Fatal("esc closes the reader")
	}
}

func TestChangingASettingAsksForTheNextChoice(t *testing.T) {
	dir := t.TempDir()
	bin, log := filepath.Join(dir, "sto"), filepath.Join(dir, "args")
	os.WriteFile(bin, []byte("#!/bin/sh\necho \"$@\" > "+log+"\necho '{\"done\": true, \"message\": \"\"}'\n"), 0o755)
	m := loadedModel(t)
	m.c = sto.Client{Bin: bin}
	set := &sto.Settings{Lang: "es", Langs: []string{"en", "es"}}
	next, _ := m.Update(loaded{"settings", set, nil})
	m = next.(Model)
	m.tab = tSettings
	m, cmd := press(m, "enter") // the first setting is the language
	if cmd == nil {
		t.Fatal("enter on a setting changes it")
	}
	if msg := cmd().(tea.BatchMsg)[0](); msg.(actDone).err != nil { // [1] is the spinner
		t.Fatal(msg.(actDone).err)
	}
	if got, _ := os.ReadFile(log); strings.TrimSpace(string(got)) != "act set lang en" {
		t.Fatalf("sto got %q", got)
	}
}

func TestTheReaderTellsYourTurnsFromClaudes(t *testing.T) {
	m, _ := press(loadedModel(t), "enter")
	m.st.Labels["tui_you"], m.st.Labels["tui_claude"] = "you", "Claude"
	next, _ := m.Update(loaded{"detail", &sto.Detail{Title: "first", Turns: []sto.Turn{
		{Who: "user", Markdown: "why is it slow"}, {Who: "claude", Markdown: "because of the index"}}}, nil})
	var mine, theirs string
	for _, l := range strings.Split(ansi.Strip(next.(Model).View().Content), "\n") {
		if strings.Contains(l, "why is it slow") {
			mine = l
		}
		if strings.Contains(l, "because of the index") {
			theirs = l
		}
	}
	// each turn carries its own bar down its left edge, and they differ
	if !strings.Contains(mine, "▌") || strings.Contains(theirs, "▌") || !strings.Contains(theirs, "│") {
		t.Fatalf("mine = %q\ntheirs = %q", mine, theirs)
	}
}

func TestGroupsFoldOneByOneOrAllAtOnce(t *testing.T) {
	m := loadedModel(t)
	m.items[tChats] = append(m.items[tChats], item{kind: "chat", id: "3", title: "third", group: "q", mtime: 0.5})
	m.rebuild(tChats)
	if m, _ = press(m, "c"); len(m.lists[tChats].lines) != 2 { // title p, title q
		t.Fatalf("c folds every group: %v", describe(m.lists[tChats].lines))
	}
	m, _ = press(m, "space") // the cursor is on the first title
	if got := fmt.Sprint(describe(m.lists[tChats].lines)); got != "[title p 2 false first second spacer title q 1 false folded]" {
		t.Fatalf("space opens the group under the cursor: %v", got)
	}
	if m, _ = press(m, "c"); len(m.lists[tChats].lines) != 2 {
		t.Fatal("c folds them all again while one is open")
	}
	if m, _ = press(m, "c"); len(m.lists[tChats].lines) != 6 {
		t.Fatalf("c opens them all when every one is folded: %v", describe(m.lists[tChats].lines))
	}
}

func TestTheSpinnerTurnsWhileAnActRuns(t *testing.T) {
	m := loadedModel(t)
	m.busy = "bringing chats"
	before := strings.Join(m.footer(80), "\n")
	next, cmd := m.Update(tickMsg{})
	if after := strings.Join(next.(Model).footer(80), "\n"); after == before || cmd == nil || !strings.Contains(ansi.Strip(after), "bringing chats") {
		t.Fatalf("before %q, after %q, cmd %v", before, after, cmd)
	}
	m.busy = ""
	if _, cmd := m.Update(tickMsg{}); cmd != nil {
		t.Fatal("the spinner stops when the act ends")
	}
}

func TestHomeAndEndJumpToTheEnds(t *testing.T) {
	m := loadedModel(t)
	end := tea.KeyPressMsg{Code: tea.KeyEnd}
	next, _ := m.Update(end)
	if m = next.(Model); m.selected() == nil || m.selected().id != "2" {
		t.Fatalf("end selects the last row, got %+v", m.selected())
	}
	next, _ = m.Update(tea.KeyPressMsg{Code: tea.KeyHome})
	if m = next.(Model); m.cur().cur != 0 {
		t.Fatalf("home goes to the first line, got %d", m.cur().cur)
	}
}

func TestGroupTitlesLineTheirColumnsUp(t *testing.T) {
	m := loadedModel(t)
	a := ansi.Strip(m.titleRow(line{group: "proj", count: 12}, 60, false))
	b := ansi.Strip(m.titleRow(line{group: "a-much-longer-project", count: 3, here: true}, 60, false))
	if ansi.StringWidth(a) != 60 || ansi.StringWidth(b) != 60 {
		t.Fatalf("widths %d %d", ansi.StringWidth(a), ansi.StringWidth(b))
	}
	// the counts end on the same column whatever the name, and no rule runs between
	end := func(r, sub string) int { return ansi.StringWidth(r[:strings.Index(r, sub)+len(sub)]) }
	if end(a, "12 chats") != end(b, "3 chats") || strings.Contains(a+b, "─") {
		t.Fatalf("\n%q\n%q", a, b)
	}
}

func TestTheSearchFilterKeepsOneKind(t *testing.T) {
	m := loadedModel(t)
	m.searching = true
	next, _ := m.Update(searched{seq: m.seq, v: &sto.Search{Hits: []sto.Hit{
		{Kind: "session", Label: "a chat", Ref: map[string]any{"id": "c", "project": "p"}},
		{Kind: "memory", Label: "a memory", Ref: map[string]any{"project": "p", "machine": "m", "slug": "s"}}}}})
	m, _ = press(next.(Model), "f") // all -> chats
	var titles []string
	for _, l := range m.lists[tSearch].lines {
		if l.it != nil {
			titles = append(titles, l.it.title)
		}
	}
	if fmt.Sprint(titles) != "[a chat]" {
		t.Fatalf("f keeps the chats only: %v", titles)
	}
}

func TestActionOnAGroupTitleBringsItsCloudChats(t *testing.T) {
	dir := t.TempDir()
	bin, log := filepath.Join(dir, "sto"), filepath.Join(dir, "args")
	os.WriteFile(bin, []byte("#!/bin/sh\necho \"$@\" > "+log+"\necho '{\"done\": true, \"message\": \"\"}'\n"), 0o755)
	m := loadedModel(t)
	m.c = sto.Client{Bin: bin}
	m, _ = press(m, "home") // the title of p, which holds one chat only in the cloud
	if m.selected() != nil {
		t.Fatal("home lands on the group title")
	}
	m, cmd := press(m, "a")
	if cmd == nil {
		t.Fatal("a on a title brings the group's cloud chats")
	}
	cmd().(tea.BatchMsg)[0]()
	if got, _ := os.ReadFile(log); strings.TrimSpace(string(got)) != "act bring-chats p" {
		t.Fatalf("sto got %q", got)
	}
}

func TestCloudChatsAreCountedOnTheirProjectNotOnTheCard(t *testing.T) {
	m := loadedModel(t)
	screen := ansi.Strip(m.View().Content)
	if strings.Contains(screen, "in the cloud you can bring") {
		t.Fatal("the card no longer carries the chats only in the cloud")
	}
	if r := ansi.Strip(m.titleRow(line{group: "p", count: 2}, 60, false)); !strings.Contains(r, "2 chats") || !strings.HasSuffix(strings.TrimRight(r, " "), "↑1 ↓1") {
		t.Fatalf("the title of p counts its one chat in the cloud: %q", r)
	}
}

func TestRowsSitIndentedUnderTheirGroup(t *testing.T) {
	m := loadedModel(t)
	it := &item{kind: "chat", title: "x", state: "both"}
	grouped, _ := press(m, "j")
	flat, _ := press(m, "b")
	g, f := ansi.Strip(grouped.row(it, 60, false)), ansi.Strip(flat.row(it, 60, false))
	if !strings.HasPrefix(g, "   ● x") || !strings.HasPrefix(f, " ● x") {
		t.Fatalf("grouped %q\nflat    %q", g, f)
	}
}

func TestLiveSearchWaitsForAPauseAndDropsStaleAnswers(t *testing.T) {
	m := loadedModel(t)
	m, cmd := press(m, "/", "s")
	if cmd == nil {
		t.Fatal("each key schedules a search after a pause")
	}
	if next, cmd := m.Update(searchAfter{m.seq}); cmd != nil || next.(Model).searchBusy {
		t.Fatal("one letter does not search")
	}
	m, _ = press(m, "y")
	if _, cmd := m.Update(searchAfter{m.seq - 1}); cmd != nil {
		t.Fatal("a pause that a later key superseded does nothing")
	}
	next, cmd := m.Update(searchAfter{m.seq})
	if m = next.(Model); cmd == nil || !m.searchBusy {
		t.Fatal("two letters and a pause search")
	}
	hits := &sto.Search{Hits: []sto.Hit{{Kind: "memory", Label: "old", Ref: map[string]any{"project": "p", "machine": "m", "slug": "o"}}}}
	if next, _ = m.Update(searched{seq: m.seq - 1, v: hits}); len(next.(Model).items[tSearch]) != 0 {
		t.Fatal("an answer to an older query is dropped")
	}
	if next, _ = m.Update(searched{seq: m.seq, v: hits}); len(next.(Model).items[tSearch]) != 1 || next.(Model).searchBusy {
		t.Fatal("the answer to the current query lands")
	}
}

// fakeSto is a sto that records its arguments and answers done.
func fakeSto(t *testing.T) (sto.Client, func() string) {
	dir := t.TempDir()
	bin, log := filepath.Join(dir, "sto"), filepath.Join(dir, "args")
	os.WriteFile(bin, []byte("#!/bin/sh\necho \"$@\" > "+log+"\necho '{\"done\": true, \"message\": \"\"}'\n"), 0o755)
	return sto.Client{Bin: bin}, func() string { b, _ := os.ReadFile(log); return strings.TrimSpace(string(b)) }
}

func TestMarkedItemsAreDeletedTogetherAfterAskingWhere(t *testing.T) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c = c
	m, _ = press(m, "x", "j", "x") // both chats of p
	if len(m.marked) != 2 {
		t.Fatalf("marked = %v", m.marked)
	}
	if m, _ = press(m, "d"); m.del == nil || len(m.del.targets) != 2 {
		t.Fatal("d asks where to delete the marked items")
	}
	if !strings.Contains(ansi.Strip(m.View().Content), "first") {
		t.Fatal("the question lists what goes")
	}
	m, cmd := press(m, "2")
	if cmd == nil || m.del != nil || len(m.marked) != 0 {
		t.Fatal("2 deletes everywhere, closes the question and clears the marks")
	}
	cmd().(tea.BatchMsg)[0]()
	if got := args(); got != "act delete --scope everywhere chat:1 chat:2" {
		t.Fatalf("sto got %q", got)
	}
}

func TestAMemoryCannotBeDeletedOnlyHere(t *testing.T) {
	m := loadedModel(t)
	m.items[tMemories] = []item{{kind: "memory", id: "p/pc/s", title: "s", group: "p"}}
	m.rebuild(tMemories)
	m.tab = tMemories
	m, _ = press(m, "d")
	if m.del == nil {
		t.Fatal("d on a memory asks")
	}
	if m, cmd := press(m, "1"); cmd != nil || m.del == nil {
		t.Fatal("this machine only is refused for a memory, and the question stays")
	}
	if m, _ = press(m, "esc"); m.del != nil {
		t.Fatal("esc cancels")
	}
}

func TestSettingsAreNotDeletable(t *testing.T) {
	m := loadedModel(t)
	next, _ := m.Update(loaded{"settings", &sto.Settings{Lang: "en", Langs: []string{"en"}}, nil})
	m = next.(Model)
	m.tab = tSettings
	if m, _ = press(m, "x", "d"); m.del != nil || len(m.marked) != 0 {
		t.Fatal("a setting is neither marked nor deleted")
	}
}

func TestTheDeleteButtonsAnswerClicks(t *testing.T) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c = c
	m, _ = press(m, "d") // the chat under the cursor
	m = click(t, m, "1  tui_del_here")
	if m.del != nil || m.busy == "" {
		t.Fatal("clicking this machine runs the deletion")
	}
	for args() == "" {
		time.Sleep(10 * time.Millisecond)
	}
	if got := args(); got != "act delete --scope here chat:1" {
		t.Fatalf("sto got %q", got)
	}
}

// actArgs runs the act cmd returns and gives back what sto was called with.
func actArgs(t *testing.T, cmd tea.Cmd, args func() string) string {
	t.Helper()
	if cmd == nil {
		t.Fatal("no act ran")
	}
	for i := 0; args() == "" && i < 200; i++ {
		time.Sleep(10 * time.Millisecond)
	}
	return args()
}

func TestASkillOnlyInTheCloudIsBrought(t *testing.T) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c = c
	m.items[tTools] = []item{{kind: "skill", id: "repo:x", title: "x", group: "Skills", state: "repo"}}
	m.rebuild(tTools)
	m.tab = tTools
	_, cmd := press(m, "a")
	if got := actArgs(t, cmd, args); got != "act bring skill:x" {
		t.Fatalf("sto got %q", got)
	}
}

func TestAProjectGetsItsFolderTypedIn(t *testing.T) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c, m.chats.Folders = c, map[string]*string{}
	m, _ = press(m, "w")
	if m.ask == nil || m.ask.value != "/" {
		t.Fatalf("w asks for the folder, starting from where the TUI runs: %+v", m.ask)
	}
	m, _ = press(m, "t", "m", "p")
	m, cmd := press(m, "enter")
	if got := actArgs(t, cmd, args); got != "act set-folder p /tmp" || m.ask != nil {
		t.Fatalf("sto got %q", got)
	}
}

func settingsModel(t *testing.T) (Model, func() string) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c = c
	set := &sto.Settings{Lang: "en", Langs: []string{"en", "es"}, Badge: false,
		Icons: []string{"desktop", "laptop"}, Colors: []string{"cyan", "green"}, Cloud: "git@github.com:me/brain.git"}
	set.Look.Icon, set.Look.Color = "desktop", "cyan"
	set.Modules = []sto.Module{{ID: "skills", Enabled: true}, {ID: "hooks"}}
	next, _ := m.Update(loaded{"settings", set, nil})
	m = next.(Model)
	m.tab = tSettings
	return m, args
}

func TestEverySettingChangesFromTheList(t *testing.T) {
	for _, c := range []struct{ id, want string }{
		{"icon", "act set icon laptop"},
		{"color", "act set color green"},
		{"badge", "act set badge on"},
		{"module:hooks", "act set module hooks on"},
		{"module:skills", "act set module skills off"},
	} {
		m, args := settingsModel(t)
		m.lists[tSettings].pick(c.id)
		if m.selected() == nil || m.selected().id != c.id {
			t.Fatalf("%s is not in the list", c.id)
		}
		_, cmd := press(m, "enter")
		if got := actArgs(t, cmd, args); got != c.want {
			t.Errorf("%s: sto got %q, want %q", c.id, got, c.want)
		}
	}
	m, _ := settingsModel(t)
	m.lists[tSettings].pick("cloud")
	if _, cmd := press(m, "enter"); m.selected().id != "cloud" || cmd != nil {
		t.Fatal("the cloud's URL is shown, not changed")
	}
}

func TestThePlanUsageSitsInTheFooter(t *testing.T) {
	m := loadedModel(t)
	m.st.Labels["mod_5h"], m.st.Labels["mod_week"] = "5h", "wk"
	u := &sto.Usage{Limits: []sto.Limit{{Kind: "session", Percent: 88}, {Kind: "weekly_all", Percent: 25}, {Kind: "weekly_scoped", Percent: 3}}}
	next, _ := m.Update(loaded{"usage", u, nil})
	if f := ansi.Strip(strings.Join(next.(Model).footer(160), "\n")); !strings.HasSuffix(strings.TrimRight(f, " "), "5h 88% · wk 25%") {
		t.Fatalf("footer = %q", f)
	}
}

func TestUpdateAsksFirstAndGraphOpens(t *testing.T) {
	m := loadedModel(t)
	c, args := fakeSto(t)
	m.c = c
	m.st.Update, m.st.UpdateLog = 2, []string{"feat: one", "fix: two"}
	m, _ = press(m, "u")
	if !m.updating || !strings.Contains(ansi.Strip(m.View().Content), "fix: two") {
		t.Fatal("u shows what the update brings before applying it")
	}
	m, cmd := press(m, "enter")
	if got := actArgs(t, cmd, args); got != "act update" || m.updating {
		t.Fatalf("sto got %q", got)
	}
	m, args = settingsModel(t)
	_, cmd = press(m, "g")
	if got := actArgs(t, cmd, args); got != "act graph" {
		t.Fatalf("sto got %q", got)
	}
}

func TestANarrowFooterWrapsWithoutCuttingAKey(t *testing.T) {
	m := loadedModel(t)
	lines := m.footer(40)
	if len(lines) < 2 {
		t.Fatalf("40 columns should take more than one line: %q", lines)
	}
	all := ansi.Strip(strings.Join(lines, " "))
	for _, l := range lines {
		if w := lipgloss.Width(l); w > 40 {
			t.Errorf("line %q is %d wide", ansi.Strip(l), w)
		}
	}
	if strings.Contains(all, "…") || !strings.Contains(all, "?") || !strings.Contains(all, "q") {
		t.Fatalf("footer = %q", all)
	}
	if next, _ := press(m, "?"); !next.keys {
		t.Fatal("? opens the list of keys")
	}
}

func TestSettingsSectionsCarryNoCount(t *testing.T) {
	m, _ := settingsModel(t)
	titles := 0
	for _, l := range m.lists[tSettings].lines {
		if l.group == "" || l.it != nil {
			continue
		}
		titles++
		if row := strings.TrimSpace(ansi.Strip(m.titleRow(l, 80, false))); strings.ContainsAny(row[len(row)-1:], "0123456789") {
			t.Errorf("section title %q ends in a count", row)
		}
	}
	if titles == 0 {
		t.Fatal("no section titles in settings")
	}
}

func TestAMultilineTitleStaysOnItsRow(t *testing.T) {
	m := loadedModel(t)
	it := &item{kind: "chat", title: "Auto-merging scripts/x.py\n/...\tmore", group: "p"}
	r := ansi.Strip(m.row(it, 100, false))
	if strings.Contains(r, "\n") || !strings.Contains(r, "Auto-merging scripts/x.py /... more") {
		t.Fatalf("row broke or lost the title: %q", r)
	}
}

func TestASyncShowsItsPercentInTheCard(t *testing.T) {
	m := loadedModel(t)
	m.ch = make(chan tea.Msg, 1)
	var tm tea.Model = m
	tm, _ = tm.Update(stepMsg{text: "Pushing", pct: 40})
	v := ansi.Strip(tm.(Model).View().Content)
	if !strings.Contains(v, "40%") || !strings.Contains(v, "█") || !strings.Contains(v, "Pushing") {
		t.Fatalf("no bar in the card:\n%s", v)
	}
}
