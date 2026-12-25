"""Initialize the mounted state directory then irreversibly drop root for the API.
Railway mounts volumes root-owned; the request-handling process never runs as root.
"""
import os,pwd,stat
from pathlib import Path

def main():
    os.umask(0o077)
    port=os.environ.get("PORT","8000")
    state=Path(os.environ.get("TWIGGY_DB","/app/state/twiggy.db")).parent
    state.mkdir(parents=True,exist_ok=True)
    if os.geteuid()==0:
        worker=pwd.getpwnam("twiggy")
        os.chown(state,worker.pw_uid,worker.pw_gid)
        os.chmod(state,0o700)
        # Only SQLite files in the application-managed state directory.
        path=Path(os.environ.get("TWIGGY_DB","/app/state/twiggy.db"))
        for entry in (path,Path(str(path)+"-wal"),Path(str(path)+"-shm")):
            if entry.exists() and not entry.is_symlink() and stat.S_ISREG(entry.stat().st_mode):
                os.chown(entry,worker.pw_uid,worker.pw_gid)
                os.chmod(entry,0o600)
        os.setgroups([]);os.setgid(worker.pw_gid);os.setuid(worker.pw_uid)
        os.environ["HOME"]=worker.pw_dir
    os.environ["TWIGGY_INTERNAL_URL"]="http://127.0.0.1:"+port
    os.execvp("uvicorn",["uvicorn","twiggy.main:app","--host","0.0.0.0","--port",port])

if __name__=="__main__":main()
