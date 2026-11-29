from hashlib import sha256
def fingerprint(text):
    return sha256(text.encode("utf-8")).hexdigest()
