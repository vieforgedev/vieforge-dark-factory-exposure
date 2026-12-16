# Run Exposure Stage 2

From `stage-2/`, build and start the service offline:

```sh
docker build -t exposure-stage-2 . && docker run --name exposure-stage-2 --network none -e PORT=8080 -v exposure-stage-2-data:/data exposure-stage-2
```

The service listens on `PORT` (8080 by default). An isolated container can be probed at `http://127.0.0.1:8080/health` from within its network namespace. The named volume preserves state across restarts.
