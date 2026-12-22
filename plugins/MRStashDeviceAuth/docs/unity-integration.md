# Unity 6 Integration

## GraphQL metadata
```csharp
var request = new HttpRequestMessage(HttpMethod.Post,
    $"http://{piHost}:9997/graphql");
request.Headers.Authorization =
    new AuthenticationHeaderValue("Bearer", deviceToken);
request.Content = new StringContent(
    JsonConvert.SerializeObject(new { query = "{ findScenes { scenes { id title } } }" }),
    Encoding.UTF8, "application/json");
var response = await httpClient.SendAsync(request);
```

## Video stream (VideoPlayer)
```csharp
// Token goes in the query string — VideoPlayer cannot set custom headers
// on the underlying native stream request.
videoPlayer.url = $"http://{piHost}:9997/stream/{sceneId}?token={deviceToken}";
videoPlayer.Play();
```

**Why query string for the stream?**
Unity 6's `VideoPlayer` hands the URL directly to Android's ExoPlayer for
hardware-accelerated decoding. There is no API surface to inject headers
before ExoPlayer opens the connection. The sidecar accepts the token as
`?token=` on `/stream/*` (and as `Authorization: Bearer` on `/graphql`).

**Seek / scrub support:**
ExoPlayer automatically issues HTTP `Range` requests when the user seeks.
The sidecar forwards `Range` headers and mirrors `206 Partial Content`
responses from Stash, so scrubbing works out of the box.

**Supported formats:**
Unity 6 VideoPlayer on Android (Quest) supports H.264/H.265 MP4, MKV, and
WebM. Stash streams the original file — if Stash's transcoder is enabled,
it will also transcode on the fly. HLS/m3u8 is **not** supported by Unity's
built-in VideoPlayer without a third-party plugin (AVPro Video, HISPlayer).

---

Back to the [README](../README.md).
