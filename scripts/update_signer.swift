// Ed25519 tool for DiskPulse update manifests. Compiled and driven by scripts/release.py.
// Private keys are read from stdin only (never from arguments), so they do not appear in `ps`.
//
//   update-signer generate                 -> {"private": b64, "public": b64}   (stdout, consumed by release.py)
//   update-signer public  < private.b64    -> public key b64
//   update-signer sign FILE < private.b64  -> signature b64 over the exact bytes of FILE
//   update-signer verify FILE SIG PUBLIC   -> exit 0 if valid
import CryptoKit
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data(("update-signer: " + message + "\n").utf8))
    exit(1)
}

func privateKeyFromStdin() -> Curve25519.Signing.PrivateKey {
    let input = FileHandle.standardInput.readDataToEndOfFile()
    guard let text = String(data: input, encoding: .utf8),
          let raw = Data(base64Encoded: text.trimmingCharacters(in: .whitespacesAndNewlines)),
          let key = try? Curve25519.Signing.PrivateKey(rawRepresentation: raw) else { fail("bad private key on stdin") }
    return key
}

func read(_ path: String) -> Data {
    guard let data = FileManager.default.contents(atPath: path) else { fail("cannot read \(path)") }
    return data
}

let args = CommandLine.arguments
switch args.count > 1 ? args[1] : "" {
case "generate":
    let key = Curve25519.Signing.PrivateKey()
    print("{\"private\": \"\(key.rawRepresentation.base64EncodedString())\", " +
          "\"public\": \"\(key.publicKey.rawRepresentation.base64EncodedString())\"}")
case "public":
    print(privateKeyFromStdin().publicKey.rawRepresentation.base64EncodedString())
case "sign" where args.count == 3:
    let key = privateKeyFromStdin()
    guard let signature = try? key.signature(for: read(args[2])) else { fail("signing failed") }
    print(signature.base64EncodedString())
case "verify" where args.count == 5:
    let signatureText = String(decoding: read(args[3]), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    guard let signature = Data(base64Encoded: signatureText),
          let publicRaw = Data(base64Encoded: args[4]),
          let publicKey = try? Curve25519.Signing.PublicKey(rawRepresentation: publicRaw) else { fail("bad signature or key") }
    guard publicKey.isValidSignature(signature, for: read(args[2])) else { fail("signature does NOT match") }
    print("ok")
default:
    fail("usage: generate | public | sign FILE | verify FILE SIG PUBLIC")
}
