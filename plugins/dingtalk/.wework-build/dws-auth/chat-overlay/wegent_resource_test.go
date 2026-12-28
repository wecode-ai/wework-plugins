// SPDX-License-Identifier: Apache-2.0
package chat

import (
	"context"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"
	"testing/synctest"
	"time"
)

func TestWegentResourceTimeoutRemovesPartialDownload(t *testing.T) {
	dir := t.TempDir()
	synctest.Test(t, func(t *testing.T) {
		deadline := time.Now().Add(50 * time.Second)
		defer WegentResourceDownloads(deadline)()
		client := &http.Client{Transport: resourceRoundTripper(func(req *http.Request) (*http.Response, error) {
			reader, writer := io.Pipe()
			go func() {
				defer writer.Close()
				if _, err := io.WriteString(writer, "partial"); err != nil {
					t.Errorf("streaming partial body: %v", err)
					return
				}
				// The virtual clock advances once the download blocks on the next read.
				<-req.Context().Done()
				if req.Context().Err() != context.DeadlineExceeded || !time.Now().Equal(deadline) {
					t.Error("download did not time out at the cloud deadline")
				}
				files, err := os.ReadDir(dir)
				if err != nil || len(files) != 1 || files[0].Name() == "image.png" {
					t.Errorf("expected one unpublished partial file, got %v, %v", files, err)
				} else if data, err := os.ReadFile(filepath.Join(dir, files[0].Name())); err != nil || string(data) != "partial" {
					t.Error("partial bytes were not written before timeout")
				}
				writer.CloseWithError(req.Context().Err())
			}()
			return &http.Response{StatusCode: http.StatusOK, Body: reader, ContentLength: -1}, nil
		})}
		_, err := resourceDownload(context.Background(), client, "https://download.dingtalk.com/image.png", nil, filepath.Join(dir, "image.png"), false)
		if err == nil || !time.Now().Equal(deadline) {
			t.Fatal("expected a deadline error during the transfer")
		}
		if files, err := os.ReadDir(dir); err != nil || len(files) != 0 {
			t.Fatalf("timeout left files in the workspace: %v, %v", files, err)
		}
	})
}

func TestWegentResourceChecksServiceBeforeEveryRequest(t *testing.T) {
	const public = "https://oss-photos.oss-cn-hangzhou.aliyuncs.com/image.png"
	const internal = "https://oss-photos.oss-cn-hangzhou-internal.aliyuncs.com/image.png"
	defer WegentResourceDownloads(time.Now().Add(time.Minute))()
	requests := 0
	client := &http.Client{Transport: resourceRoundTripper(func(req *http.Request) (*http.Response, error) {
		requests++
		if req.URL.String() != public {
			t.Fatal("internal OSS endpoint reached the transport")
		}
		return &http.Response{StatusCode: http.StatusFound, Header: http.Header{"Location": {internal}}, Body: http.NoBody}, nil
	})}
	dest := filepath.Join(t.TempDir(), "image.png")
	for _, address := range []string{internal, public} {
		if _, err := resourceDownload(context.Background(), client, address, nil, dest, false); err == nil {
			t.Error("accepted internal OSS destination")
		}
	}
	if requests != 1 {
		t.Fatalf("expected only the public request, got %d", requests)
	}
}
