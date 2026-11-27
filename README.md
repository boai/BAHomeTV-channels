# BAHomeTV-channels

[BAHomeTV](https://github.com/boai/BAHomeTV) 的公开频道数据仓库。只存放聚合后的
`channels.json` 和生成脚本，供应用匿名拉取；**不包含应用源码、安装包或任何密钥**。
主代码仓库为私有仓库。

## 数据地址

- GitHub Raw（应用首选）：
  `https://raw.githubusercontent.com/boai/BAHomeTV-channels/main/channels.json`
- jsDelivr CDN（备用镜像）：
  `https://cdn.jsdelivr.net/gh/boai/BAHomeTV-channels@main/channels.json`

数据采用 `schemaVersion: 1` 的 JSON 格式：

```json
{
  "schemaVersion": 1,
  "updatedAt": "2026-11-27T02:47:36Z",
  "channels": [
    {
      "id": "cctv-1",
      "name": "CCTV-1 综合",
      "number": 1,
      "group": "央视",
      "region": "",
      "sources": [
        { "url": "http://example.com/stream.m3u8", "ua": "", "headers": {} }
      ]
    }
  ]
}
```

- `group` 取值：`央视`、`卫视`、`地方台`；`region` 仅地方台使用。
- 每个频道最多保留 5 条公开源，播放失败时应用会自动切换下一条。
- 频道号唯一且稳定；周更时按 `id` 保留已有频道号。

## 更新机制

GitHub Actions 每周自动重新聚合公开源并提交（每周日 03:00 UTC，即北京时间
11:00），也可在 Actions 页面手动触发 `update-channels` 工作流：

1. 运行 `python3 tools/build_playlist.py --output channels.json --preserve channels.json`
2. 数据无变化时不写文件、不提交，避免空提交
3. 有变化时以 `github-actions[bot]` 身份提交并推送

## 本地生成

```bash
python3 tools/build_playlist.py --output channels.json --preserve channels.json
```

仅依赖 Python 3.9+ 标准库。自动更新只信任上游主地址；`--allow-mirrors` 仅供在
网络受限的环境中本地生成时使用，工作流不会启用它。

## 来源与致谢

频道数据由以下公开项目聚合生成（仅取频道名称与公开播放地址）：

- [Guovin/iptv-api](https://github.com/Guovin/iptv-api)
- [fanmingming/live](https://github.com/fanmingming/live)
- [vbskycn/iptv](https://github.com/vbskycn/iptv)
- [Kimentanm/aptv](https://github.com/Kimentanm/aptv)
- [iptv-org/iptv](https://github.com/iptv-org/iptv)

## 免责声明

- 本仓库只收集第三方公开提供的播放地址，**不托管、不制作、不转播、不存储任何
  视频内容**。
- 数据仅供个人和家庭学习、自用，请勿用于商业用途或公开传播。
- 公开源可能侵犯版权或随时失效，本仓库不保证其可用性与合法性；请优先使用持牌
  IPTV 或有线电视服务。
- 如认为某项数据侵犯了您的权利，请在本仓库提交 Issue，维护者会核实并移除。

## 许可

生成脚本 `tools/build_playlist.py` 采用 MIT 许可证，详见 [LICENSE](LICENSE)；
上游数据归属与完整说明见 [NOTICE](NOTICE)。
