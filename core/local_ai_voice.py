"""Offline spoken station alerts projected from existing incident history.

Read-only; no detector, worker, receiver control, cloud request or model.
Only fixed phrases are synthesized. Raw logs and user text are never spoken.
"""
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import math
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import urllib.request
import wave
import re
import shutil
import sqlite3
import subprocess
import threading
import time

from core import local_ai_recovery as recovery
from core.local_ai_resources import run_voice as _run_measured

FRESH_SECONDS = 120
LIMIT = 20
_RULE_LABELS = {
    "usb_identity": "Configured USB receiver identity",
    "ais_service": "A I S service",
    "adsb_service": "A D S B service",
    "ais_input": "A I S raw input flow",
    "adsb_samples": "A D S B raw sample flow",
    "adsb_drops": "A D S B dropped sample threshold",
    "ram": "Available memory",
    "disk": "Free disk space",
    "temperature": "CPU temperature",
    "ais_motion": "A I S reported speed",
    "ais_course": "A I S reported course",
    "ais_loop": "A I S movement pattern",
    "ais_consistency": "A I S report consistency",
    "adsb_fields": "A D S B report quality",
    "ais_rate": "A I S message rate",
    "ais_density": "A I S traffic density",
    "adsb_rate": "A D S B message rate",
    "adsb_density": "A D S B traffic density",
    "load": "CPU load",
}
PHRASES = {
    "test": "S D R Control Center voice alerts are active.",
    "usb_identity_opened": "Warning. A configured USB receiver is missing or its identity needs attention.",
    "ais_service_opened": "Warning. A I S service failure or recovery budget exhausted.",
    "adsb_service_opened": "Warning. A D S B service failure or recovery budget exhausted.",
    "ais_input_opened": "Warning. A I S raw input flow has stalled.",
    "adsb_samples_opened": "Warning. A D S B raw sample flow has stalled.",
    "adsb_drops_opened": "Warning. A D S B dropped sample threshold exceeded.",
    "ram_opened": "Warning. Available memory is low.",
    "disk_opened": "Warning. Free disk space is low.",
    "temperature_opened": "Warning. CPU temperature threshold exceeded.",
    "ais_motion_opened": "A sudden reported vessel speed reduction has been detected.",
    "ais_course_opened": "An unusual reported vessel course change has been detected.",
    "ais_loop_opened": "A possible circular vessel movement has been detected.",
    "ais_consistency_opened": "Inconsistent vessel speed or position reports have been detected.",
    "adsb_fields_opened": "Unusual A D S B report quality has been detected. Check the dashboard.",
    "ais_rate_opened": "The received A I S message rate is unusually low.",
    "ais_density_opened": "The received vessel traffic density is unusual.",
    "adsb_rate_opened": "The received A D S B message rate is unusually low.",
    "adsb_density_opened": "The received aircraft traffic density is unusual.",
    "load_opened": "Warning. CPU load threshold exceeded.",
}
for _rule, _label in _RULE_LABELS.items():
    PHRASES[_rule+"_cleared"] = _label+" check has returned to normal."
for _prefix,_label in (("ais","A I S receiver"),("adsb","A D S B receiver"),("receiver","Receiver")):
    PHRASES[_prefix+"_attempt"] = _label+" automatic recovery started."
    PHRASES[_prefix+"_verified"] = _label+" automatic recovery completed. Decoder runtime verified."
    PHRASES[_prefix+"_failed"] = "Warning. "+_label+" automatic recovery unsuccessful."
    PHRASES[_prefix+"_attention"] = "Warning. "+_label+" runtime verification requires attention."

def _available(code,caps):
    return not ((code.startswith("ais_") and not caps.get("ais",False)) or
                (code.startswith("adsb_") and not caps.get("adsb",False)))

def _event(identifier,code,stamp,now,caps):
    if (code not in PHRASES or not _available(code,caps) or
            not isinstance(identifier,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}",identifier)
            or not math.isfinite(stamp) or not 0<=now-stamp<=FRESH_SECONDS):
        return None
    return {"id":identifier,"code":code,"epoch":stamp}

def recovery_events(root,now,caps):
    """Reuse the classified recovery table; a missing or stale DB stays silent."""
    path=root/recovery.SOURCE
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            meta=dict(db.execute("SELECT key,value FROM meta"))
            if not 0<=now-float(meta["last_scan"])<=recovery.INTERVAL*3:
                return []
            rows=db.execute(
                "SELECT id,ts,receiver,service,kind,attempt FROM events WHERE ts BETWEEN ? AND ? ORDER BY ts DESC,rowid DESC LIMIT 200",
                (now-FRESH_SECONDS-300,now)).fetchall()
        active={}
        events=[]
        for key,stamp,receiver,service,kind,attempt in reversed(rows):
            if kind=="attempt":
                active[receiver]=(service,stamp)
                if attempt!=1:
                    continue
            elif kind in ("verified","failed","attention"):
                prior=active.pop(receiver,None)
                if not service and prior and 0<=stamp-prior[1]<=300:
                    service=prior[0]
            else:
                continue
            # Unknown receiver service has a generic message, not an inferred identity.
            prefix={"ais-catcher":"ais","readsb":"adsb"}.get(service,"receiver")
            if prefix=="receiver" and not (caps.get("ais") or caps.get("adsb")):
                continue
            event=_event("recovery-"+key,prefix+"_"+kind,stamp,now,caps)
            if event:
                events.append(event)
        return events
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,OverflowError):
        return []

def snapshot(root,anomaly,caps,*,now=None):
    now=time.time() if now is None else now
    events=[]
    if anomaly.get("enabled") and anomaly.get("status")=="monitoring":
        for row in anomaly.get("history",[]):
            rule,transition=row.get("rule"),row.get("transition")
            if rule not in _RULE_LABELS or transition not in ("opened","cleared"):
                continue
            try:
                stamp=datetime.fromisoformat(row["timestamp"]).timestamp()
                event=_event("alert-"+row["id"]+"-"+transition,rule+"_"+transition,stamp,now,caps)
            except (ValueError,TypeError,KeyError,OverflowError):
                continue
            if event:
                events.append(event)
        events.extend(recovery_events(root,now,caps))
    return {"epoch":now,"events":sorted(events,key=lambda e:(e["epoch"],e["id"]))[-LIMIT:]}

_SYNTH_LOCK=threading.Lock()

@lru_cache(maxsize=32)
def audio(code, language="en"):
    """Return bounded, locally rendered fixed speech; no shell or arbitrary text."""
    text=phrases(language).get(code)
    if text is None:
        raise ValueError("Unknown voice alert.")
    with _SYNTH_LOCK:
        ffmpeg=shutil.which("ffmpeg")
        if ffmpeg and language == "en":
            try:
                result=_run_measured([ffmpeg,"-nostdin","-hide_banner","-loglevel","error",
                    "-threads","1","-filter_threads","1","-f","lavfi","-i",
                    "flite=text="+text+":voice=slt","-t","12","-ar","16000","-ac","1",
                    "-b:a","48k","-f","mp3","pipe:1"],stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,timeout=8,check=True)
                if 100<len(result.stdout)<=128*1024:
                    return result.stdout,"audio/mpeg"
            except (OSError,subprocess.SubprocessError):
                pass
        engine=shutil.which("espeak-ng") or shutil.which("espeak")
        if engine:
            try:
                result=_run_measured([engine,"--stdout","-v","nl" if language == "nl" else "en-us","-s","155",text],
                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=8,check=True)
                if 44<len(result.stdout)<=1024*1024 and result.stdout.startswith(b"RIFF"):
                    return result.stdout,"audio/wav"
            except (OSError,subprocess.SubprocessError):
                pass
        raise RuntimeError("Local voice synthesis unavailable. English requires FFmpeg with flite or eSpeak; Dutch requires eSpeak.")


# Only a fixed, translated vocabulary is ever spoken.
DUTCH = {
    "test": "De gesproken meldingen van S D R Control Center zijn actief.",
    "usb_identity_opened": "Let op. Een ingestelde USB ontvanger ontbreekt of de identiteit moet worden gecontroleerd.",
    "ais_service_opened": "Let op. De A I S service heeft een storing of het maximum aantal herstelpogingen is bereikt.",
    "adsb_service_opened": "Let op. De A D S B service heeft een storing of het maximum aantal herstelpogingen is bereikt.",
    "ais_input_opened": "Let op. De ruwe A I S gegevensstroom is gestopt.",
    "adsb_samples_opened": "Let op. De ruwe A D S B gegevensstroom is gestopt.",
    "adsb_drops_opened": "Let op. Er gaan te veel A D S B samples verloren.",
    "ram_opened": "Let op. Er is weinig werkgeheugen beschikbaar.",
    "disk_opened": "Let op. Er is weinig vrije schijfruimte beschikbaar.",
    "temperature_opened": "Let op. De processortemperatuur is te hoog.",
    "ais_motion_opened": "Een plotselinge gemelde snelheidsafname van een schip is gedetecteerd.",
    "ais_course_opened": "Een opvallende gemelde koerswijziging van een schip is gedetecteerd.",
    "ais_loop_opened": "Een mogelijk cirkelende scheepsbeweging is gedetecteerd.",
    "ais_consistency_opened": "Inconsistente snelheids- of positiemeldingen van een schip zijn gedetecteerd.",
    "adsb_fields_opened": "Opvallende kwaliteit van A D S B meldingen is gedetecteerd. Controleer het dashboard.",
    "ais_rate_opened": "Het aantal ontvangen A I S berichten is ongebruikelijk laag.",
    "ais_density_opened": "De ontvangen scheepvaartdichtheid is afwijkend.",
    "adsb_rate_opened": "Het aantal ontvangen A D S B berichten is ongebruikelijk laag.",
    "adsb_density_opened": "De ontvangen luchtvaartdichtheid is afwijkend.",
    "load_opened": "Let op. De processorbelasting is te hoog.",
}
for _rule, _label in {
    "usb_identity": "De USB ontvangeridentiteit",
    "ais_service": "De A I S service",
    "adsb_service": "De A D S B service",
    "ais_input": "De A I S gegevensstroom",
    "adsb_samples": "De A D S B gegevensstroom",
    "adsb_drops": "Het aantal verloren A D S B samples",
    "ram": "Het beschikbare werkgeheugen",
    "disk": "De vrije schijfruimte",
    "temperature": "De processortemperatuur",
    "ais_motion": "De gemelde vaarsnelheid",
    "ais_course": "De gemelde scheepskoers",
    "ais_loop": "Het scheepsbewegingspatroon",
    "ais_consistency": "De consistentie van A I S meldingen",
    "adsb_fields": "De kwaliteit van A D S B meldingen",
    "ais_rate": "Het aantal ontvangen A I S berichten",
    "ais_density": "De ontvangen scheepvaartdichtheid",
    "adsb_rate": "Het aantal ontvangen A D S B berichten",
    "adsb_density": "De ontvangen luchtvaartdichtheid",
    "load": "De processorbelasting",
}.items():
    DUTCH[_rule+"_cleared"] = _label+" is weer normaal."
for _prefix,_label in (("ais","De A I S ontvanger"),("adsb","De A D S B ontvanger"),("receiver","De ontvanger")):
    DUTCH[_prefix+"_attempt"] = _label+" wordt automatisch hersteld."
    DUTCH[_prefix+"_verified"] = _label+" is automatisch hersteld. De decoder is gecontroleerd."
    DUTCH[_prefix+"_failed"] = "Let op. Automatisch herstel is mislukt. "+_label+" vereist aandacht."
    DUTCH[_prefix+"_attention"] = "Let op. De werking van "+_label.lower().removeprefix("de ")+" moet worden gecontroleerd."

# Pinned upstream releases; model and configuration bytes are checked against
# the upstream catalog. Known model SHA-256 values provide an additional check.
PIPER_VERSION = "1.4.2"
VOICES = {
    "nathalie": ("nl", "nl_BE-nathalie-medium", "nl/nl_BE/nathalie/medium", "v1.0.0",
                 "49cf48023861f9fd42e13a8632f068fee67d1ce244a6ee38f29595afbf0a6be4"),
    "ronnie": ("nl", "nl_NL-ronnie-medium", "nl/nl_NL/ronnie/medium", "1af0d6b01d3dbe698a426f0c3424650ef77fc131", None),
    "cori": ("en", "en_GB-cori-medium", "en/en_GB/cori/medium", "v1.0.0",
             "1899f98e5fb8310154f3c2973f4b8a929ba7245e722b3d3a85680b833d95f10d"),
    "jenny": ("en", "en_GB-jenny_dioco-medium", "en/en_GB/jenny_dioco/medium", "v1.0.0",
              "469c630d209e139dd392a66bf4abde4ab86390a0269c1e47b4e5d7ce81526b01"),
}
_MAX_WAV = 2 * 1024 * 1024
_CACHE_REV = "1"

def phrases(language):
    if language == "en":
        return PHRASES
    if language == "nl":
        return DUTCH
    raise ValueError("Invalid voice language.")

def validate_voice(engine, language, voice):
    phrases(language)
    if engine not in ("basic", "piper"):
        raise ValueError("Invalid speech engine.")
    if engine == "piper" and (not isinstance(voice,str) or voice not in VOICES or VOICES[voice][0] != language):
        raise ValueError("Invalid voice for the selected language.")

def _voice_dir(ai_dir, voice):
    if voice not in VOICES:
        raise ValueError("Unknown Piper voice.")
    parent = ai_dir / ("voice-cache-"+_CACHE_REV)
    path = parent / voice
    if ai_dir.is_symlink() or parent.is_symlink() or path.is_symlink():
        raise RuntimeError("Refusing symbolic voice cache.")
    return path

def _receipt(voice):
    lang, model, _, revision, _ = VOICES[voice]
    digest = hashlib.sha256(json.dumps(phrases(lang),sort_keys=True,ensure_ascii=True).encode()).hexdigest()
    return {"model":model,"revision":revision,"piper":PIPER_VERSION,"phrases":digest}

def _wav(path):
    if path.is_symlink() or not path.is_file() or not 44 < path.stat().st_size <= _MAX_WAV:
        raise RuntimeError("Invalid or missing cached voice audio.")
    data = path.read_bytes()
    if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
        raise RuntimeError("Invalid cached WAV audio.")
    return data

def ready(ai_dir, voice):
    try:
        path = _voice_dir(ai_dir,voice)
        receipt = path/"receipt.json"
        if receipt.is_symlink() or receipt.stat().st_size > 4096 or json.loads(receipt.read_text()) != _receipt(voice):
            return False
        return all((path/(code+".wav")).is_file() and not (path/(code+".wav")).is_symlink()
                   and 44 < (path/(code+".wav")).stat().st_size <= _MAX_WAV
                   for code in phrases(VOICES[voice][0]))
    except (OSError,ValueError,RuntimeError,KeyError,TypeError):
        return False

def cached_audio(ai_dir, voice, code):
    if voice not in VOICES or code not in phrases(VOICES[voice][0]):
        raise ValueError("Invalid Piper voice or alert.")
    if not ready(ai_dir,voice):
        raise RuntimeError("Prepare the selected Piper voice first, or select Basic TTS.")
    return _wav(_voice_dir(ai_dir,voice)/(code+".wav")), "audio/wav"

def _download(url, path, maximum, check):
    size = 0
    start = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"SDRCC-Piper"}),timeout=30) as response, path.open("xb") as out:
        if not response.geturl().startswith("https://"):
            raise RuntimeError("Insecure voice download redirect.")
        while True:
            check()
            if time.monotonic()-start > 300:
                raise RuntimeError("Voice download timed out.")
            chunk=response.read(1024*1024)
            if not chunk:
                break
            size+=len(chunk)
            if size > maximum:
                raise RuntimeError("Voice download is too large.")
            out.write(chunk)
    if not size:
        raise RuntimeError("Empty voice download.")

def _verify_asset(path, metadata, sha256=None):
    if path.stat().st_size != metadata["size_bytes"]:
        raise RuntimeError("Voice download size mismatch.")
    md5=hashlib.md5(usedforsecurity=False)
    strong=hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda:source.read(1024*1024),b""):
            md5.update(chunk)
            strong.update(chunk)
    if md5.hexdigest()!=metadata["md5_digest"] or (sha256 and strong.hexdigest()!=sha256):
        raise RuntimeError("Voice download checksum mismatch.")

_RENDER_SCRIPT = """
import json, sys, wave
from pathlib import Path
from piper import PiperVoice
voice = PiperVoice.load(sys.argv[1], use_cuda=False)
target = Path(sys.argv[2])
for code, text in json.loads(sys.argv[3]).items():
    with wave.open(str(target / (code + '.wav')), 'wb') as output:
        voice.synthesize_wav(text, output)
"""

def prepare_piper(ai_dir, voice, progress, check):
    """Explicit opt-in setup; no engine/model loaded during incident playback."""
    path=_voice_dir(ai_dir,voice)
    if ready(ai_dir,voice):
        return
    lang,model,folder,revision,strong=VOICES[voice]
    parent=path.parent
    parent.mkdir(exist_ok=True)
    if shutil.disk_usage(parent).free < 1536*1024**2:
        raise RuntimeError("At least 1.5 GiB free disk space is required for voice preparation.")
    with tempfile.TemporaryDirectory(prefix=".prepare-",dir=parent) as tmp:
        stage=Path(tmp)
        cache=stage/"ready"
        cache.mkdir()
        check()
        progress("Downloading voice model and verifying assets…")
        base="https://huggingface.co/rhasspy/piper-voices/resolve/"+revision+"/"
        catalog=stage/"voices.json"
        _download(base+"voices.json",catalog,4*1024**2,check)
        files=json.loads(catalog.read_text())[model]["files"]
        for filename,maximum,expected in ((model+".onnx",128*1024**2,strong),
                                          (model+".onnx.json",128*1024,None),
                                          ("MODEL_CARD",128*1024,None)):
            asset=stage/filename
            _download(base+folder+"/"+filename,asset,maximum,check)
            _verify_asset(asset,files[folder+"/"+filename],expected)
        shutil.copyfile(stage/"MODEL_CARD",cache/"MODEL_CARD")
        check()
        progress("Installing Piper into a temporary isolated environment…")
        nice=shutil.which("nice")
        if not nice:
            raise RuntimeError("Voice preparation requires nice.")
        env=dict(os.environ,OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",MKL_NUM_THREADS="1")
        def run(args,timeout):
            check()
            try:
                _run_measured([nice,"-n","15",*map(str,args)],check=True,timeout=timeout,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
            except (OSError,subprocess.SubprocessError) as exc:
                raise RuntimeError("Piper setup or synthesis failed. Check Python venv, available wheels, network and free resources.") from exc
        run([sys.executable,"-m","venv",stage/"venv"],120)
        python=stage/"venv/bin/python"
        run([python,"-m","pip","--isolated","--disable-pip-version-check","install",
             "--index-url","https://pypi.org/simple","--only-binary=:all:","--no-cache-dir",
             "--retries","2","--timeout","30","piper-tts=="+PIPER_VERSION],600)
        check()
        progress("Pre-rendering all fixed station alerts with Piper…")
        # Keep inference on one CPU where Linux affinity is available.
        runner=[]
        taskset=shutil.which("taskset")
        if taskset and hasattr(os,"sched_getaffinity"):
            runner=[taskset,"-c",str(min(os.sched_getaffinity(0)))]
        run([*runner,python,"-c",_RENDER_SCRIPT,stage/(model+".onnx"),cache,
             json.dumps(phrases(lang),ensure_ascii=True)],600)
        for code in phrases(lang):
            audio_path=cache/(code+".wav")
            _wav(audio_path)
            with wave.open(str(audio_path),"rb") as wav:
                if wav.getnchannels()!=1 or wav.getsampwidth()!=2 or not 0<wav.getnframes()/wav.getframerate()<=30:
                    raise RuntimeError("Unexpected Piper WAV format.")
        check()
        (cache/"receipt.json").write_text(json.dumps(_receipt(voice)),encoding="utf-8")
        if path.exists():
            shutil.rmtree(path)
        os.replace(cache,path)
