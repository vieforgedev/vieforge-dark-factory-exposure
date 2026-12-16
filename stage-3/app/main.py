import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.store import Store
from app.domain import Domain
from app.api import create_server


def main():
    port = int(os.environ.get("PORT", "8080"))
    store = Store()
    domain = Domain(store)
    server = create_server(domain, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
