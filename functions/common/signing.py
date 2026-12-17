"""RS256 through the OpenSSL 3 library used by the Linux Python runtime."""
import ctypes as c
from ctypes.util import find_library


def sign_rs256(pem: str, message: bytes) -> bytes:
    library = c.CDLL(find_library("crypto") or "libcrypto.so.3")
    pointer, size = c.c_void_p, c.c_size_t

    def bind(name, result, *arguments):
        function = getattr(library, name)
        function.restype = result
        function.argtypes = arguments
        return function

    bio_new = bind("BIO_new_mem_buf", pointer, c.c_char_p, c.c_int)
    bio_free = bind("BIO_free", c.c_int, pointer)
    read_key = bind("PEM_read_bio_PrivateKey", pointer, pointer, pointer, pointer, pointer)
    free_key = bind("EVP_PKEY_free", None, pointer)
    new_context = bind("EVP_MD_CTX_new", pointer)
    free_context = bind("EVP_MD_CTX_free", None, pointer)
    sha256 = bind("EVP_sha256", pointer)
    is_key_type = bind("EVP_PKEY_is_a", c.c_int, pointer, c.c_char_p)
    init = bind("EVP_DigestSignInit", c.c_int, pointer, pointer, pointer, pointer, pointer)
    sign = bind("EVP_DigestSign", c.c_int, pointer, pointer, c.POINTER(size), c.c_char_p, size)

    raw = pem.encode()
    bio = bio_new(raw, len(raw))
    if not bio:
        raise RuntimeError("Cannot load signing key")
    try:
        # Service account PEM keys are unencrypted. Supply an empty passphrase
        # so a malformed configuration can never trigger an interactive prompt.
        key = read_key(bio, None, None, c.cast(c.c_char_p(b""), pointer))
    finally:
        bio_free(bio)
    if not key:
        raise RuntimeError("Cannot load signing key")
    try:
        if is_key_type(key, b"RSA") != 1:
            raise RuntimeError("Signing key must be RSA")
        context = new_context()
        if not context:
            raise RuntimeError("Cannot initialize signature")
        try:
            length = size()
            if init(context, None, sha256(), None, key) != 1 or sign(context, None, c.byref(length), message, len(message)) != 1:
                raise RuntimeError("Cannot initialize signature")
            output = c.create_string_buffer(length.value)
            if sign(context, output, c.byref(length), message, len(message)) != 1:
                raise RuntimeError("Cannot sign token assertion")
            return output.raw[:length.value]
        finally:
            free_context(context)
    finally:
        free_key(key)
