import socket
for p in (8000, 8010):
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(('127.0.0.1', p))
        print(p, 'OPEN', flush=True)
    except Exception as e:
        print(p, 'CLOSED', type(e).__name__, flush=True)
    finally:
        s.close()
