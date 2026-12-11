//go:build !windows

package main

import "errors"

func edgePath() (string, error) {
	return "", errors.New("主机窗口只在 Windows 上打开")
}
