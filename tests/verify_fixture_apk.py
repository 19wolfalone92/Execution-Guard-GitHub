"""Verify the actual test APK using Android SDK tools."""
import hashlib,json,os,re,subprocess
from pathlib import Path
from eggithub.engines import verify_zip
def main():
    sdk=Path(os.environ["ANDROID_HOME"])
    tools=sdk/"build-tools/35.0.0"
    apk=Path("fixtures/android/app/build/outputs/apk/debug/app-debug.apk")
    raw=apk.read_bytes()
    sha=hashlib.sha256(raw).hexdigest()
    result=verify_zip(raw,sha)
    signature=subprocess.check_output([str(tools/"apksigner"),"verify","--verbose","--print-certs",str(apk)],text=True)
    badging=subprocess.check_output([str(tools/"aapt"),"dump","badging",str(apk)],text=True)
    assert "name='org.executionguard.fixture'" in badging and "versionCode='1'" in badging and "versionName='1.0.0'" in badging
    assert "sdkVersion:'26'" in badging and "targetSdkVersion:'35'" in badging
    cert=re.search(r"certificate SHA-256 digest: ([a-fA-F0-9]+)",signature)
    assert cert and len(cert.group(1))==64
    out=Path("android-evidence");out.mkdir(exist_ok=True)
    (out/"fixture-debug.apk").write_bytes(raw)
    result.update({"commit":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
      "run_id":os.environ["GITHUB_RUN_ID"],"package":"org.executionguard.fixture","version_name":"1.0.0","version_code":1,
      "min_sdk":26,"target_sdk":35,"certificate_sha256":cert.group(1),"signature_verified":True,
      "scope":"debug fixture only; no installation or update compatibility claimed"})
    (out/"apk-report.json").write_text(json.dumps(result,indent=2)+"\n")
    (out/"signature.txt").write_text(signature)
    (out/"badging.txt").write_text(badging)
    print("APK_REPORT="+json.dumps(result,separators=(",",":")))
if __name__=="__main__":main()
