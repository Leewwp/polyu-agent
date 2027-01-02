# 前端开发与测试

## 安装与检查

建议使用 Node.js 24.15.0 或更高的 24.x 版本。以下命令从仓库根目录开始。`npm ci` 会按[锁文件](package-lock.json)重新安装依赖。

```bash
cd frontend
npm ci
npm run typecheck
npm run lint
npm test
npm run check:waitfor
npm run build
```

上述命令覆盖类型、代码规范、单元测试、异步断言检查与生产构建。依赖审计另见[前端工作流](../.github/workflows/frontend.yml)。

在 `frontend/` 下只运行站点静态资源测试时，用 `npm test -- src/staticPublicAssets.test.ts`。确认测试报告列出该文件且用例通过。

## 联调后端

按[贡献指南](../CONTRIBUTING.md#后端)准备后端。在 `frontend/` 下执行 `npm run dev`，打开 Vite 输出的本地地址。

[开发代理](vite.config.ts)把 `/api` 请求转发到配置的后端地址，保留完整路径。[后端配置](../bootstrap/src/main/resources/application.yaml)的上下文路径为 `/api/ragent`。例如浏览器请求 `/api/ragent/knowledge-base` 时，后端应收到同一路径。使用具备相应权限的测试账号，在网络面板确认请求与返回内容。

| 现象 | 核对项 |
| --- | --- |
| 连接被拒绝 | 确认目标后端正在运行，代理目标与实际监听端口一致。 |
| 返回 HTML 或找不到资源 | 检查 `VITE_API_BASE_URL` 与请求路径，确保 `/api/ragent` 只出现一次。修改代理配置后重启自己的 Vite 实例。 |
| 提示未登录或无权限 | 确认当前账号有访问权限，并通过同一开发地址登录。检查响应中的业务状态。 |

在启动终端按 Ctrl+C 即可停止自己的开发服务器。
