import re
def sub(f, old, new, count=1):
    s=open(f).read()
    assert s.count(old)==count, (f,old,s.count(old))
    open(f,'w').write(s.replace(old,new))
def imp(f):
    s=open(f).read()
    if re.search(r'^from \. import .*\bsafeio\b', s, re.M): return
    m=re.search(r'^from \.\w', s, re.M)
    if m:
        s=s[:m.start()]+'from . import safeio\n'+s[m.start():]
    else:
        tops=list(re.finditer(r'^(?:from [\w.]+ )?import [^(\n]+\n', s, re.M))
        k=tops[-1].end()
        s=s[:k]+'\nfrom . import safeio\n'+s[k:]
    open(f,'w').write(s)

imp('store.py')
f='status.py'
sub(f,'data = json.loads(Path(path).read_text(encoding="utf8", errors="replace"))','data = safeio.loads(safeio.read_regular(path).decode("utf8", "replace"))')
sub(f,'state = json.loads(state_file.read_text(encoding="utf8", errors="replace"))','state = safeio.loads(safeio.read_regular(state_file).decode("utf8", "replace"))',2)
sub(f,'manifest = json.loads(manifest_file.read_text(encoding="utf8", errors="replace"))','manifest = safeio.loads(safeio.read_regular(manifest_file).decode("utf8", "replace"))')
sub(f,'state = json.loads(_read_regular(artifact_path(outdir, "index.state.json")))','state = safeio.loads(safeio.read_regular(artifact_path(outdir, "index.state.json")))')
s=open(f).read()
i=s.index('def _read_regular'); j=s.index('def _artifacts_intact')
s=s[:i]+s[j:]
s=s.replace('_read_regular(','safeio.read_regular(').replace('def safeio.read_regular(','def _x(')
s=re.sub(r'json\.loads\(', 'safeio.loads(', s)
open(f,'w').write(s); imp(f)
f='graphdiff.py'
sub(f,'''        with open(artifact_path(index_dir, name), encoding="utf8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):''','''        data = safeio.loads(safeio.read_regular(artifact_path(index_dir, name)).decode("utf8"))
    except (OSError, ValueError):''')
sub(f,'data = json.loads(idx_path.read_text(encoding="utf8"))','data = safeio.loads(safeio.read_regular(idx_path).decode("utf8"))')
f='viz.py'
sub(f,'meta = json.loads(artifact_path(outdir, "index.json").read_text(encoding="utf8"))','meta = safeio.loads(safeio.read_regular(artifact_path(outdir, "index.json")))'); imp(f)
s=open(f).read(); s=s.replace('''            first = overview.read_text(encoding="utf8").split("\\n", 1)[0]''','''            first = safeio.read_regular(overview).decode("utf8").split("\\n", 1)[0]'''); open(f,'w').write(s)
f='cli_query.py'
sub(f,'''        raw = path.read_text(encoding="utf8")
        data = json.loads(raw)''','''        raw = safeio.read_regular(path).decode("utf8")
        data = safeio.loads(raw)''')
sub(f,'except ValueError as exc:\n        raise _corrupt_index(out, exc) from None\n    if getattr','except (OSError, ValueError) as exc:\n        raise _corrupt_index(out, exc) from None\n    if getattr')
sub(f,'manifest = json.loads(manifest_path.read_text(encoding="utf8", errors="replace"))','manifest = safeio.loads(safeio.read_regular(manifest_path).decode("utf8", "replace"))'); imp(f)
f='export.py'
sub(f,'''        with open(target, encoding="utf8", newline="\\n") as fh:
            stats = json.load(fh)''','''        stats = safeio.loads(safeio.read_regular(target).decode("utf8"))''')
sub(f,'''        with open(target, encoding="utf8", newline="\\n") as fh:
            manifest = json.load(fh)''','''        manifest = safeio.loads(safeio.read_regular(target).decode("utf8"))''')
sub(f,'data = json.load(fh)\n    except (OSError, ValueError, KeyError)','data = safeio.loads(fh.read())\n    except (OSError, ValueError, KeyError)')
sub(f,'''        not ignore.exists()
        or ignore.read_text(encoding="utf8", errors="replace") in LOCAL_GITIGNORES''','''        not os.path.lexists(ignore)
        or safeio.read_text(ignore) in LOCAL_GITIGNORES''')
sub(f,'''        if src.exists():
            dst = staging_dir''','''        if src.is_file():  # a directory or FIFO there is nobody's output
            dst = staging_dir''')
sub(f,'with suppress(OSError), open(manifest, "rb") as fh:','with suppress(OSError), safeio.open_regular(manifest) as fh:'); imp(f)
for f,old in (('cli_build.py','not ignore.exists() or ignore.read_text(encoding="utf8", errors="replace") in ('),):
    sub(f,old,'not os.path.lexists(ignore) or safeio.read_text(ignore) in ('); imp(f)
f='tasks.py'
sub(f,'''        not ignore.exists()
        or ignore.read_text(encoding="utf8", errors="replace") in LOCAL_GITIGNORES''','''        not os.path.lexists(ignore)
        or safeio.read_text(ignore) in LOCAL_GITIGNORES'''); imp(f)
