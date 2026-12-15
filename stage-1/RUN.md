docker build -t exposure-stage-1 .
docker run -e PORT=8080 -p 8080:8080 -v exposure-data:/data --network none exposure-stage-1
