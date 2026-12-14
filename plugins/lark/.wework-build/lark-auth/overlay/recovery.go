// SPDX-License-Identifier: MIT
package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"

	"github.com/larksuite/cli/internal/core"
	"github.com/larksuite/cli/internal/keychain"
)

// CLI user tokens normally share a system keychain across every config directory.
// Keep this attempt's grant under the host-owned source, including during detach.
type attemptKeys struct {
	directory string
	appID     string
	appSecret string
}

func (k attemptKeys) path(service, key string) (string, error) {
	if service != keychain.LarkCliService || !strings.HasPrefix(key, k.appID+":") || !validString(key) {
		return "", denied
	}
	return filepath.Join(k.directory, "grant-"+fingerprint(key)+".json"), nil
}

func (k attemptKeys) Get(service, key string) (string, error) {
	if service == keychain.LarkCliService && key == "appsecret:"+k.appID {
		return k.appSecret, nil
	}
	path, err := k.path(service, key)
	if err != nil {
		return "", err
	}
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return "", keychain.ErrNotFound
	}
	if err != nil || !info.Mode().IsRegular() || info.Size() > 65536 {
		return "", denied
	}
	raw, err := os.ReadFile(path)
	if err != nil || !json.Valid(raw) {
		return "", denied
	}
	return string(raw), nil
}

func (k attemptKeys) Set(service, key, value string) error {
	path, err := k.path(service, key)
	if err != nil || len(value) > 65536 || !json.Valid([]byte(value)) {
		return denied
	}
	return atomicJSON(path, json.RawMessage(value))
}

func (k attemptKeys) Remove(service, key string) error {
	path, err := k.path(service, key)
	if err != nil {
		return err
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return denied
	}
	return nil
}

func useAttempt(directory string, login bool) error {
	// Resolve only the existing application identity before switching stores.
	// Neither the original users nor the app secret go into the attempt config.
	original, err := core.LoadMultiAppConfig()
	if err != nil || !filepath.IsAbs(directory) {
		return denied
	}
	cfg, err := appConfig(original)
	if err != nil {
		return denied
	}
	if err := os.Setenv("LARKSUITE_CLI_CONFIG_DIR", directory); err != nil {
		return denied
	}
	core.SetCurrentWorkspace(core.WorkspaceLocal)
	keychain.WegentAccess = attemptKeys{directory, cfg.AppID, cfg.AppSecret}
	if login {
		if _, err := os.Lstat(core.GetConfigPath()); !errors.Is(err, os.ErrNotExist) {
			return denied
		}
		app := *original.CurrentAppConfig("")
		app.Users = nil
		app.AppSecret = core.SecretInput{Ref: &core.SecretRef{Source: "keychain", ID: "appsecret:" + cfg.AppID}}
		return core.SaveMultiAppConfig(&core.MultiAppConfig{
			StrictMode: original.StrictMode, CurrentApp: app.ProfileName(), Apps: []core.AppConfig{app},
		})
	}
	attempt, err := core.LoadMultiAppConfig()
	if err != nil {
		return denied
	}
	app := attempt.CurrentAppConfig("")
	if app == nil || app.AppId != cfg.AppID || app.Brand != cfg.Brand {
		return denied
	}
	return nil
}
