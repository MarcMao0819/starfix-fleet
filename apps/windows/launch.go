package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

func installedEdge() (string, error) {
	for _, variable := range []string{"ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"} {
		if root := os.Getenv(variable); filepath.IsAbs(root) {
			file := filepath.Join(root, "Microsoft", "Edge", "Application", "msedge.exe")
			if stat, err := os.Stat(file); err == nil && !stat.IsDir() {
				return file, nil
			}
		}
	}
	return "", errors.New("找不到 Microsoft Edge。请安装桌面版 Edge 后重试")
}

func integratedMode(hostMode, wezterm bool, target string) bool {
	return (!hostMode && target == "") || (hostMode && wezterm)
}

func fleetHome(explicit, appData string) (string, error) {
	if explicit != "" {
		return filepath.Abs(explicit)
	}
	if appData == "" {
		return "", errors.New("找不到本机用户的数据目录，请用 -fleet-home 指定")
	}
	return filepath.Join(appData, "Starfix", "fleet"), nil
}

func pythonPath() (string, error) {
	for _, name := range []string{"python", "python3"} {
		path, err := exec.LookPath(name)
		if err != nil {
			continue
		}
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		out, probeErr := exec.CommandContext(ctx, path, "-c", "import sys;print('starfix-python' if sys.version_info >= (3,9) else '')").Output()
		cancel()
		if probeErr == nil && strings.TrimSpace(string(out)) == "starfix-python" {
			return path, nil
		}
	}
	return "", errors.New("找不到 Python 3.9 或更高版本。请安装 Python 并勾选 Add python.exe to PATH，再双击 Starfix")
}

func commander(home, directory, edge string) error {
	python, err := pythonPath()
	if err != nil {
		return err
	}
	for _, file := range []string{"commander.py", filepath.Join("web", "commander.html")} {
		if _, err := os.Stat(filepath.Join(directory, file)); err != nil {
			return errors.New("请先全部解压 Starfix ZIP，再双击 Starfix.exe")
		}
	}
	cmd := exec.Command(python, "-B", filepath.Join(directory, "commander.py"), "--home", home, "--edge", edge)
	cmd.Env = append(os.Environ(), "PYTHONUTF8=1")
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("指挥台没有正常启动或关闭。%s", strings.TrimSpace(string(out)))
	}
	return nil
}
