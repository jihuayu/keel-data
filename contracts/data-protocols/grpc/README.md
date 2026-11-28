# gRPC interoperability

`interop.proto` defines a unary method and all three streaming shapes. Each
message in `fixtures/interop.json` carries the exact five-byte gRPC frame
prefix (`compressed` flag plus big-endian message length) and the protobuf
payload.

The fixture set pins:

- unary, client-streaming, server-streaming, and bidirectional calls;
- response headers, trailers-only responses, and trailer status codes;
- the canonical status-code to HTTP mapping;
- deadline encoding and `DEADLINE_EXCEEDED`;
- client reset and local `CANCELLED` without trailers;
- HTTP/2 stream-window backpressure, pause, `WINDOW_UPDATE`, and resume.

Unknown status codes MUST be treated as `UNKNOWN`; trailers without a
`grpc-status` are malformed. `grpc-message` uses percent-encoding. A local
cancellation never fabricates remote trailers.
