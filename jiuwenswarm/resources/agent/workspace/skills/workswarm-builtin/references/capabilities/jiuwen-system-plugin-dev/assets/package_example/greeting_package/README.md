# 输入区问候面板系统插件

本示例在会话输入区上方显示一条后端问候语，只用于演示最小包结构、入口工厂、Handler 和 UI contribution。
其他系统插件必须重新选择自己的事件、Ops、槽位、依赖和验收动作。

## 安装与验证

```text
/extension install "<最终 ZIP 的绝对路径>"
/extension query example.greeting-panel
```

安装后核对 package ID、版本和活动安装目录，再打开或恢复目标会话，由用户确认输入区上方是否出现问候语。
安装成功和渲染回执都不能代替实际页面确认。

## 修改

验收尚未结束时，修改并测试源码，把已验证文件同步到活动安装副本后执行：

```text
/extension reload example.greeting-panel
/extension query example.greeting-panel
```

验收结束后的新需求使用同 ID 的新版本 ZIP，不能靠 reload 覆盖旧版本。

## 卸载

```text
/extension uninstall example.greeting-panel
/extension query example.greeting-panel
```

开发入口是 `greeting/extension.py`。新增同包模块时使用相对导入，不把 `greeting` 当作全局可导入包，
并从最终 ZIP 通过真实管理器验证加载和业务效果。
