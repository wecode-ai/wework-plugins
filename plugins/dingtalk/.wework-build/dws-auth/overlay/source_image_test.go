// SPDX-License-Identifier: Apache-2.0
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"image"
	"image/png"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"slices"
	"sync/atomic"
	"testing"
	"time"
)

func sourceImageTestArguments() []string {
	return []string{downloadSourceImage, "chat", "message", "download-media", "--type", "mediaId",
		"--resource-id", "resource-fixture", "--message-id", "message-fixture",
		"--open-conversation-id", "conversation-fixture", "--format", "json"}
}

func TestSourceImageArgumentsExcludeUnscopedSwitches(t *testing.T) {
	args := sourceImageTestArguments()
	if !allowed(args) {
		t.Fatal("exact native image command rejected")
	}
	for _, extra := range [][]string{
		{"--output=/outside"}, {"--output", "/outside"}, {"-o/tmp/out"}, {"--token=override"},
		{"--profile=foreign"}, {"--resource-id=other"}, {"--dry-run"}, {"--help"}, {"--", "write"},
	} {
		if allowed(append(slices.Clone(args), extra...)) {
			t.Fatalf("accepted unscoped arguments %q", extra)
		}
	}
	fallback := append(slices.Clone(args[1:]), "--output=/outside")
	if allowed(fallback) {
		t.Fatal("ordinary CLI accepted caller-provided output")
	}
	changedCommand := slices.Clone(args)
	changedCommand[3] = "send"
	if allowed(changedCommand) {
		t.Fatal("image operation accepted a different command")
	}
	flagAsValue := slices.Clone(args)
	flagAsValue[7] = "--output=/outside"
	if allowed(flagAsValue) {
		t.Fatal("image operation accepted a switch as an identifier")
	}
}

// Route signed fixture URLs to a real TLS server without changing the host
// seen by the download policy or allowing an external network request.
func routeImageFixture(t *testing.T, server *httptest.Server) {
	t.Helper()
	target, err := url.Parse(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	original := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = original })
	transport := server.Client().Transport
	http.DefaultTransport = roundTrip(func(r *http.Request) (*http.Response, error) {
		if r.URL.Host == "bucket.oss-cn-hangzhou.aliyuncs.com" || r.URL.Host == "download.dingtalk.com" {
			if r.URL.Scheme != "https" {
				t.Fatal("signed request sent without TLS")
			}
			if deadline, ok := r.Context().Deadline(); !ok || time.Until(deadline) > 50*time.Second {
				t.Error("download deadline leaves no time for cleanup before host termination")
			}
			r = r.Clone(r.Context())
			r.Host = r.URL.Host
			r.URL.Host = target.Host
		} else if r.URL.Hostname() != "127.0.0.1" {
			t.Errorf("unexpected network destination %q", r.URL.Host)
			return nil, denied
		}
		return transport.RoundTrip(r)
	})
}

const signedImageURL = "http://bucket.oss-cn-hangzhou.aliyuncs.com/a%2Fb/image.png?Signature=a%2Bb%3D&Expires=123"

func runImageDownload(t *testing.T, arguments []string, interrupt bool) ([]byte, []byte) {
	t.Helper()
	t.Chdir(t.TempDir())
	var expected bytes.Buffer
	if err := png.Encode(&expected, image.NewRGBA(image.Rect(0, 0, 2, 2))); err != nil {
		t.Fatal(err)
	}
	var downloads atomic.Int32
	mediaServer := httptest.NewTLSServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		downloads.Add(1)
		if request.URL.RequestURI() != "/a%2Fb/image.png?Signature=a%2Bb%3D&Expires=123" {
			t.Error("signed object path or query changed")
		}
		if request.Header.Get("X-Fixture-Download") != "signed" || request.Header.Get("Authorization") != "" {
			t.Error("download did not use only its signed headers")
		}
		if interrupt {
			response.Header().Set("Content-Length", "1024")
			response.Write(expected.Bytes()[:8])
			return
		}
		response.Write(expected.Bytes())
	}))
	defer mediaServer.Close()
	routeImageFixture(t, mediaServer)
	calls := serveImageMCP(t, signedImageURL, map[string]string{"X-Fixture-Download": "signed"})
	output, err := executeImageFixture(arguments)
	if (err != nil) != interrupt {
		t.Fatalf("unexpected image download result: interrupted=%v err=%v", interrupt, err)
	}
	if calls.Load() != 1 || downloads.Load() != 1 {
		t.Fatalf("MCP calls = %d, downloads = %d", calls.Load(), downloads.Load())
	}
	return output, expected.Bytes()
}

func serveImageMCP(t *testing.T, address string, headers map[string]string) *atomic.Int32 {
	t.Helper()
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		var rpc struct {
			ID     json.RawMessage
			Method string
			Params struct {
				Name      string
				Arguments map[string]string
			}
		}
		if json.NewDecoder(request.Body).Decode(&rpc) != nil {
			http.Error(response, "invalid RPC", 400)
			return
		}
		response.Header().Set("Content-Type", "application/json")
		var result any
		switch rpc.Method {
		case "initialize":
			result = map[string]any{"protocolVersion": "2025-03-26", "capabilities": map[string]any{"tools": map[string]any{}}, "serverInfo": map[string]any{"name": "synthetic-provider", "version": "1"}}
		case "notifications/initialized":
			response.WriteHeader(202)
			return
		case "tools/call":
			calls.Add(1)
			if request.Header.Get("Authorization") != "Bearer synthetic-old-access" {
				t.Error("download did not use the supplied account token")
			}
			if rpc.Params.Name != "get_resource_download_url" || rpc.Params.Arguments["resourceId"] != "resource-fixture" || rpc.Params.Arguments["openMessageId"] != "message-fixture" || rpc.Params.Arguments["openConversationId"] != "conversation-fixture" {
				t.Errorf("download lost its message binding: %+v", rpc.Params)
			}
			info, _ := json.Marshal(map[string]any{
				"resourceUrl": address,
				"headers":     headers,
			})
			result = map[string]any{"content": []any{map[string]any{"type": "text", "text": string(info)}}}
		default:
			t.Errorf("unexpected RPC method %q", rpc.Method)
			http.Error(response, "unexpected", 400)
			return
		}
		json.NewEncoder(response).Encode(map[string]any{"jsonrpc": "2.0", "id": rpc.ID, "result": result})
	}))
	routeSyntheticMCP(t, server)
	return &calls
}

func executeImageFixture(arguments []string) ([]byte, error) {
	return capture(func() int {
		if err := run(context.Background(), fixture(), arguments); err != nil {
			return 1
		}
		return 0
	})
}

func TestSourceImageRunsUpstreamWithTheSuppliedAccount(t *testing.T) {
	output, expected := runImageDownload(t, sourceImageTestArguments(), false)
	var response struct {
		ImageBase64 []byte
	}
	decoder := json.NewDecoder(bytes.NewReader(output))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&response); err != nil || decoder.Decode(new(any)) != io.EOF || !bytes.Equal(response.ImageBase64, expected) {
		t.Fatal("adapter did not return only the image bytes")
	}
}

func cloudImageArguments() []string {
	return []string{"chat", "+messages-resource-download", "--type", "mediaId",
		"--resource-id", "resource-fixture", "--message-id", "message-fixture",
		"--open-conversation-id", "conversation-fixture", "--format", "json"}
}

func TestCloudMessageResourceDownload(t *testing.T) {
	args := cloudImageArguments()
	if allowed(append(slices.Clone(args), "--output", "./caller.png")) {
		t.Fatal("business downloads must not accept a caller-controlled output path")
	}
	output, expected := runImageDownload(t, args, false)
	var response struct {
		LocalPath string
		SizeBytes int
	}
	if json.Unmarshal(output, &response) != nil || response.LocalPath != "image.png" || response.SizeBytes != len(expected) {
		t.Fatal("missing relative file path or incorrect image size")
	}
	if bytes.Contains(output, []byte("Signature")) || bytes.Contains(output, []byte("X-Fixture-Download")) {
		t.Fatal("business result exposed signed download details")
	}
	if data, err := os.ReadFile(response.LocalPath); err != nil || !bytes.Equal(data, expected) {
		t.Fatal("downloaded image does not match the message resource")
	}
}

func TestInterruptedCloudMessageDownloadCleansWorkspace(t *testing.T) {
	runImageDownload(t, cloudImageArguments(), true)
	if files, err := os.ReadDir("."); err != nil || len(files) != 0 {
		t.Fatalf("interrupted download left files in the workspace: %v, %v", files, err)
	}
}

func TestCloudMessageRedirectsConfineSignedHeaders(t *testing.T) {
	t.Chdir(t.TempDir())
	headers := map[string]string{"Authorization": "Bearer media-fixture", "X-Fixture-Download": "signed"}
	calls := serveImageMCP(t, signedImageURL, headers)
	var hops atomic.Int32
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hops.Add(1)
		if r.URL.Path == "/a/b/image.png" {
			if r.URL.Query().Get("Signature") == "" || r.Header.Get("Authorization") != headers["Authorization"] || r.Header.Get("X-Fixture-Download") != "signed" {
				t.Error("initial request is missing its signed query or headers")
			}
			http.Redirect(w, r, "https://download.dingtalk.com/next", http.StatusFound)
			return
		}
		if r.Host != "download.dingtalk.com" || r.URL.RawQuery != "" {
			t.Errorf("unexpected host or query on %s", r.URL.Path)
		}
		for _, name := range []string{"Referer", "Authorization", "X-Fixture-Download"} {
			if r.Header.Get(name) != "" {
				t.Errorf("leaked %s on %s", name, r.URL.Path)
			}
		}
		if r.URL.Path == "/next" {
			http.Redirect(w, r, "/final", http.StatusFound)
			return
		}
		io.WriteString(w, "fixture")
	}))
	defer server.Close()
	routeImageFixture(t, server)
	if _, err := executeImageFixture(cloudImageArguments()); err != nil || calls.Load() != 1 || hops.Load() != 3 {
		t.Fatalf("download failed: %v, MCP calls = %d, TLS requests = %d", err, calls.Load(), hops.Load())
	}
}

func TestCloudMessageDownloadPreservesExistingFile(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.WriteFile("image.png", []byte("original"), 0600); err != nil {
		t.Fatal(err)
	}
	calls := serveImageMCP(t, signedImageURL, nil)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Error("existing destination reached media download")
		io.WriteString(w, "replacement")
	}))
	defer server.Close()
	routeImageFixture(t, server)
	for _, flag := range []string{"--overwrite", "--overwrite=true", ""} {
		args := cloudImageArguments()
		if flag != "" {
			args = append(args, flag)
		}
		if _, err := executeImageFixture(args); err == nil {
			t.Errorf("accepted existing destination with flag %q", flag)
		}
		if flag != "" && calls.Load() != 0 {
			t.Errorf("flag %q reached MCP", flag)
		}
		if data, err := os.ReadFile("image.png"); err != nil || string(data) != "original" {
			t.Errorf("existing file changed with flag %q", flag)
		}
		if files, err := os.ReadDir("."); err != nil || len(files) != 1 {
			t.Fatalf("unexpected workspace contents: %v, %v", files, err)
		}
	}
	if calls.Load() != 1 {
		t.Errorf("expected one lookup for the default download, got %d", calls.Load())
	}
}

func TestSourceImageRejectsUnsafeOrigins(t *testing.T) {
	original := http.DefaultTransport
	defer func() { http.DefaultTransport = original }()
	http.DefaultTransport = roundTrip(func(*http.Request) (*http.Response, error) {
		t.Error("unsafe origin reached the network")
		return nil, denied
	})
	for _, endpoint := range []string{
		"http://example.com", "http://oss-cn-hangzhou.aliyuncs.com.example.com",
		"http://bucket.oss-cn-hangzhou-internal.aliyuncs.com", "http://user@oss.aliyuncs.com",
		"http://oss-pictures.oss-cn-hangzhou-internal.aliyuncs.com",
		"https://oss-pictures.OSS-CN-HANGZHOU-INTERNAL.ALIYUNCS.COM.",
		"https://oss.oss-internal.aliyuncs.com", "https://oss-pictures.other.aliyuncs.com",
		"http://oss.aliyuncs.com:80", "https://example.com",
	} {
		if _, err := downloadSourceImageBytes(context.Background(), endpoint, nil); err == nil {
			t.Errorf("accepted unsafe origin %q", endpoint)
		}
	}
}

func TestSourceImageRejectsOversizeAndCrossOriginDownload(t *testing.T) {
	var redirected atomic.Bool
	var requests atomic.Int32
	redirectTarget := httptest.NewTLSServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		redirected.Store(true)
	}))
	defer redirectTarget.Close()
	server := httptest.NewTLSServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		requests.Add(1)
		if request.URL.Path == "/redirect" {
			http.Redirect(response, request, redirectTarget.URL, http.StatusFound)
			return
		}
		response.WriteHeader(http.StatusOK)
		response.(http.Flusher).Flush()
		response.Write(bytes.Repeat([]byte{'x'}, maxSourceImageBytes+2))
	}))
	defer server.Close()
	routeImageFixture(t, server)
	const origin = "https://bucket.oss-cn-hangzhou.aliyuncs.com"
	for _, endpoint := range []string{origin + "/large", origin + "/redirect"} {
		if _, err := downloadSourceImageBytes(context.Background(), endpoint, nil); err == nil {
			t.Fatalf("accepted unsafe download %s", endpoint)
		}
	}
	if requests.Load() != 2 {
		t.Fatal("both download checks must reach the fixture")
	}
	if redirected.Load() {
		t.Fatal("cross-origin redirect received request")
	}
}
