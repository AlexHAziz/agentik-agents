// Built alongside the pinned Agentik Relay command by build.py.
package main

import (
	"context"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/agentik-dev/agentik-relay/internal/effects"
	"github.com/agentik-dev/agentik-relay/internal/gate"
	"github.com/agentik-dev/agentik-relay/internal/night"
	"github.com/agentik-dev/agentik-relay/internal/queue"
	"github.com/agentik-dev/agentik-relay/internal/relay"
)

const managedMarker = "agentik-managed-owner-v1"

func managedRoot() (string, error) {
	repo, err := toplevel()
	if err != nil {
		return "", err
	}
	return (effects.OSGit{}).Root(repo)
}

func managedOwner(root string) (bool, error) {
	st, err := os.Lstat(filepath.Join(root, ".git", managedMarker))
	if os.IsNotExist(err) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	if !st.Mode().IsRegular() {
		return false, fmt.Errorf("invalid ownership record")
	}
	return true, nil
}

func managedNativeRefused(stderr io.Writer) bool {
	root, err := managedRoot()
	if err != nil {
		return false
	} // The existing native command handles nongit working directories.
	enabled, err := managedOwner(root)
	if err != nil || enabled {
		fmt.Fprintln(stderr, "managed project: submit rows through its supervisor")
		return true
	}
	return false
}

func managedVerb(args []string, stdout, stderr io.Writer) int {
	if len(args) < 2 {
		return exitUsage
	}
	op, token := args[0], args[1]
	raw, err := hex.DecodeString(token)
	if err != nil || len(raw) != 32 {
		return exitUsage
	}
	root, err := managedRoot()
	if err != nil {
		return exitUsage
	}
	release, code := holdPid("managed-row", stderr, nil)
	if release == nil {
		return code
	}
	defer release()
	if recordsRefused(stderr) {
		return exitUsage
	}
	marker := filepath.Join(root, ".git", managedMarker)
	enabled, err := managedOwner(root)
	if err != nil {
		return exitUsage
	}
	if enabled {
		body, err := os.ReadFile(marker)
		if err != nil || strings.TrimSpace(string(body)) != token {
			fmt.Fprintln(stderr, "owner mismatch")
			return exitUsage
		}
	}
	if len(args) == 2 && (op == "enable" || op == "restore") {
		if op == "enable" && !enabled {
			file, err := os.OpenFile(marker, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
			if err != nil {
				return exitUsage
			}
			_, err = file.WriteString(token + "\n")
			if err == nil {
				err = file.Sync()
			}
			file.Close()
			if err != nil {
				return exitUsage
			}
		}
		if op == "restore" && enabled {
			if err := os.Remove(marker); err != nil {
				return exitUsage
			}
		}
		dir, err := os.Open(filepath.Dir(marker))
		if err != nil {
			return exitUsage
		}
		err = dir.Sync()
		dir.Close()
		if err != nil {
			return exitUsage
		}
		writeJSON(stdout, map[string]string{"operation": op})
		return exitOK
	}
	if !enabled || (op != "inspect" || len(args) != 3) && (op != "land" || len(args) != 6) {
		return exitUsage
	}
	id := args[2]
	state := effects.StateDir(getenv)
	groups := &effects.Groups{}
	ctx, stop := night.Trap(context.Background(), groups)
	defer stop()
	fx := withGroups(effectsFor(state, "managed"), groups)
	defer night.WatchGroups(fx, groups, state, "managed", "")()
	cfg, err := loadConfig(effects.OSFS{}, getenv, root)
	if err != nil {
		fmt.Fprintln(stderr, err)
		return exitUsage
	}
	q, err := queue.Load(root, cfg.Queue)
	if err != nil || len(q.Validate()) != 0 {
		fmt.Fprintln(stderr, "invalid project queue")
		return exitUsage
	}
	main, err := fx.Git.Head(root)
	if err != nil {
		return exitUsage
	}
	branch, err := fx.Git.Branch(root)
	if err != nil || branch != "main" {
		fmt.Fprintln(stderr, "main required")
		return exitUsage
	}
	paths, err := fx.Git.Status(root)
	if err != nil || len(paths) != 0 {
		fmt.Fprintln(stderr, "clean project root required")
		return exitUsage
	}
	for _, row := range q.Rows {
		if row.ID != id {
			continue
		}
		if row.Packet == nil || row.IsOrchestrator() || row.Parked != "" || row.Base != "" && row.Base != "main" {
			fmt.Fprintln(stderr, "row unavailable")
			return exitUsage
		}
		if op == "inspect" {
			head, _ := fx.Git.Tip(root, row.ID)
			writeJSON(stdout, map[string]string{"row": id, "base": main, "head": head, "queue_sha256": q.Hash, "merge": row.Merge})
			return exitOK
		}
		base, head, queueHash := args[3], args[4], args[5]
		if row.Merge != queue.MergeOnGreen || base != main || queueHash != q.Hash {
			fmt.Fprintln(stderr, "queue or base changed, or branch-only row")
			return exitRed
		}
		result, why, g, err := gate.Hand(fx, root, gate.Verify{Source: cfg.Packets, Limit: cfg.VerifyLimit()}, row, q)
		if code, ok := trapped(ctx, "gate", stderr); ok {
			return code
		}
		if err != nil || result != relay.GreenResult || g.Main != base || g.Head != head {
			fmt.Fprintf(stderr, "row gate refused: %s %s %v\n", result, why, err)
			return exitRed
		}
		merged, err := gate.MergeIfGreen(fx, root, g, row.ID, row.Verify)
		if err != nil {
			fmt.Fprintln(stderr, err)
			return exitRed
		}
		writeJSON(stdout, map[string]string{"row": id, "base": g.Main, "candidate": g.Head, "merged": merged})
		return exitOK
	}
	fmt.Fprintln(stderr, "absent queue row")
	return exitUsage
}
