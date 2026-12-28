<div align="center">
  <h1>Security Policy</h1>
  <p>English | <a href="docs/SECURITY-cn.md">简体中文</a></p>
</div>

## Report a vulnerability

Use GitHub’s [Report a vulnerability](https://github.com/MehverLibs/remappable-file-gateway/security/advisories/new) to report suspected vulnerabilities privately. **Do not open a public issue.**

Include the affected version, operating system, Python version, relevant gateway settings, steps to reproduce, and potential impact. Use dummy files and a minimal mapping. Remove credentials, private paths, and personal data from logs and screenshots.

I sincerely appreciate the time you take to report vulnerabilities and help keep users safe. I maintain Remappable File Gateway on my own, so I’m unable to offer a bounty or promise a specific timeline for a response or fix. Thank you for understanding.

## Secure deployment

**The default `AllowAllAuthorizer` permits every operation. Use it only in trusted local environments.** Mounting the gateway under `/rfg` does not restrict access.

- Authenticate callers in the host application and pass a custom `authorizer` to `create_app`. Grant only the required scopes. For a read-only service, deny mapping updates.
- Limit `resource_root` to files intended for sharing. Keep `data_directory` outside that tree and restrict write access to the mapping file.
- Use HTTPS across untrusted networks. Enable directory listings and WebDAV only when needed, as they can reveal file names and directory structure.
