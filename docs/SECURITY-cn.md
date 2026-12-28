<div align="center">
  <h1>安全策略</h1>
  <p><a href="../SECURITY.md">English</a> | 简体中文</p>
</div>

## 报告漏洞

如发现潜在漏洞，请通过 GitHub 的 [Report a vulnerability](https://github.com/MehverLibs/remappable-file-gateway/security/advisories/new) 私下报告。**请勿提交公开 Issue。**

请提供受影响的版本、操作系统、Python 版本、相关网关配置、复现步骤及潜在影响。请使用测试文件和最小映射示例，并从日志和截图中移除凭据、私有路径及个人信息。

衷心感谢您抽出时间报告漏洞，守护用户的安全。Remappable File Gateway 由我个人维护，恕我无法提供漏洞奖励，也无法承诺具体的响应或修复时限。感谢您的理解。

## 安全部署

**默认的 `AllowAllAuthorizer` 允许所有操作，仅适用于可信的本地环境。** 将网关挂载到 `/rfg` 路径并不能限制访问。

- 由宿主应用验证调用者身份，并向 `create_app` 传入自定义 `authorizer`。仅授予必要权限。只读服务应禁止更新映射。
- `resource_root` 下只放置可供共享的文件。将 `data_directory` 放在资源目录之外，并限制映射文件的写入权限。
- 通过不可信网络访问时请使用 HTTPS。目录索引和 WebDAV 可能暴露文件名及目录结构，请仅在需要时启用。
