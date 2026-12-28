// SPDX-License-Identifier: Apache-2.0
package chat

import (
	"context"
	"net/http"
	"time"
)

// WegentResourceURL applies the same signed URL policy as +messages-resource-download.
func WegentResourceURL(endpoint string) (string, error) {
	address, _, err := resourceDownloadInfo(map[string]any{"resourceUrl": endpoint})
	return address, err
}

// Scope the deadline to one embedded CLI invocation. Include the time spent
// resolving the resource URL so DWS can remove partial files before host exit.
func WegentResourceDeadline(deadline time.Time) func() {
	original := resourceDownload
	resourceDownload = func(ctx context.Context, client *http.Client, address string, headers map[string]string, path string, overwrite bool) (int64, error) {
		ctx, cancel := context.WithDeadline(ctx, deadline)
		defer cancel()
		return original(ctx, client, address, headers, path, overwrite)
	}
	return func() { resourceDownload = original }
}
