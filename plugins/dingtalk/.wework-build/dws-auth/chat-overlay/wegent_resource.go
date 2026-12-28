// SPDX-License-Identifier: Apache-2.0
package chat

import (
	"context"
	"errors"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// DWS also checks the scheme, port and trusted domains. Only the service
// label immediately before aliyuncs.com can identify a public OSS endpoint.
// Bucket names such as "oss-pictures" must never qualify another service.
func checkResourceService(host string) error {
	host = strings.ToLower(strings.TrimRight(host, "."))
	if prefix, ok := strings.CutSuffix(host, ".aliyuncs.com"); ok {
		service := host[strings.LastIndexByte(prefix, '.')+1:]
		if !isAliyunOSSHost(service) {
			return errors.New("expected a public OSS service")
		}
	}
	return nil
}

func checkResourceAddress(address string) error {
	parsed, err := url.Parse(address)
	if err != nil {
		return errors.New("invalid resource URL")
	}
	return checkResourceService(parsed.Hostname())
}

// WegentResourceURL applies the same signed URL policy as +messages-resource-download.
func WegentResourceURL(endpoint string) (string, error) {
	address, _, err := resourceDownloadInfo(map[string]any{"resourceUrl": endpoint})
	if err != nil {
		return "", err
	}
	if err := checkResourceAddress(address); err != nil {
		return "", err
	}
	return address, nil
}

// Scope cloud download restrictions to one embedded CLI invocation. Include
// URL resolution in the deadline so DWS can remove partial files before exit.
func WegentResourceDownloads(deadline time.Time) func() {
	original := resourceDownload
	resourceDownload = func(ctx context.Context, client *http.Client, address string, headers map[string]string, path string, overwrite bool) (int64, error) {
		if overwrite {
			return 0, errors.New("cloud resource downloads cannot overwrite files")
		}
		if err := checkResourceAddress(address); err != nil {
			return 0, err
		}
		var scoped http.Client
		if client != nil {
			scoped = *client
		}
		redirect := scoped.CheckRedirect
		scoped.CheckRedirect = func(req *http.Request, via []*http.Request) error {
			// net/http adds the previous signed URL after DWS headers are copied.
			req.Header.Del("Referer")
			if err := checkResourceService(req.URL.Hostname()); err != nil {
				return err
			}
			if redirect != nil {
				return redirect(req, via)
			}
			return nil
		}
		ctx, cancel := context.WithDeadline(ctx, deadline)
		defer cancel()
		return original(ctx, &scoped, address, headers, path, false)
	}
	return func() { resourceDownload = original }
}
