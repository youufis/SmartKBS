/**
 * SmartKBS Desktop - Electron 主进程
 *
 * 职责：
 * 1. 启动 Python 后端作为子进程（本地 API 服务）
 * 2. 等待后端就绪后创建浏览器窗口加载前端
 * 3. 窗口关闭时自动清理后端进程
 */
const { app, BrowserWindow, Menu, shell, dialog } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const http = require('http');
const fs = require('fs');
const crypto = require('crypto');

// ── 配置 ──
// 后端端口：与 backend/config.py 的 SMARTKB_PORT 同一口径（单一事实源 = 环境变量，默认 8086）。
// Electron 用它拼 uvicorn 启动参数与就绪轮询 URL；打包后的 smartkb-backend.exe 通过继承的
// SMARTKB_PORT 读到同一个值，两端不会打架。非法值（非数字/越界）按默认 8086 处理。
const _portRaw = parseInt(process.env.SMARTKB_PORT, 10);
const BACKEND_PORT = Number.isInteger(_portRaw) && _portRaw >= 1 && _portRaw <= 65535 ? _portRaw : 8086;
const BACKEND_HOST = '127.0.0.1';
const BACKEND_URL = `http://${BACKEND_HOST}:${BACKEND_PORT}`;
const BACKEND_TIMEOUT_MS = 60000;       // 后端启动超时（60 秒）
const BACKEND_POLL_INTERVAL_MS = 800;   // 轮询间隔

let mainWindow = null;
let backendProcess = null;

// 本次启动的暗号：只有 Electron 和它亲手拉起的后端知道。
// 用来回答"后端端口上应答的到底是不是我自己那个后端"——残留的旧 smartkb-backend.exe、
// 或同机器上 IIS 跑的 Web 版都可能占着这个端口，靠"端口通了"判定会把窗口开在旧程序上，
// 表现成"装了新版却还是旧界面/旧数据"。
const DESKTOP_TOKEN = crypto.randomBytes(16).toString('hex');
const SKIP_BACKEND_CHECK = String(process.env.SMARTKB_SKIP_BACKEND_CHECK || '').toLowerCase() === '1';

// ── 后端路径解析 ──
function getBackendPath() {
  if (app.isPackaged) {
    // 生产环境：extractResources 中的后端可执行文件
    const ext = process.platform === 'win32' ? '.exe' : '';
    return path.join(process.resourcesPath, 'backend', `smartkb-backend${ext}`);
  }
  // 开发环境：直接使用系统 Python
  return 'python';
}

function getBackendArgs() {
  if (app.isPackaged) {
    return [];
  }
  return ['-m', 'uvicorn', 'backend.main:app', '--host', BACKEND_HOST, '--port', String(BACKEND_PORT)];
}

function getBackendCwd() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'backend');
  }
  // 开发环境：项目根目录
  return path.join(__dirname, '..');
}

function getBackendEnv() {
  const env = { ...process.env };

  if (app.isPackaged) {
    // 生产环境：设置前端静态文件路径和用户数据目录
    const frontendPath = path.join(process.resourcesPath, 'static', 'frontend');
    if (fs.existsSync(frontendPath)) {
      env.SMARTKB_FRONTEND_PATH = frontendPath;
    }
    // 将用户数据目录设为 Electron 的用户数据目录（持久化在 AppData）
    // 安装器钩子 installer.nsh 里的 $APPDATA\smartkbs-desktop 必须与此一致
    env.SMARTKB_DATA_DIR = app.getPath('userData');
    // 「代码练习」跑学生代码用的内置 Python 解释器（embeddable，随安装包分发）。
    // 冻结后的后端自己的 sys.executable 是 smartkb-backend.exe，不能当解释器用；
    // 没有这个环境变量时后端会把 Python 标为不可用并给出明确提示。
    const embedPython = path.join(process.resourcesPath, 'python-embed', 'python.exe');
    if (fs.existsSync(embedPython)) {
      env.SMARTKB_PYTHON_EXE = embedPython;
    }
  }

  // 暗号与数据目录一起传下去（开发模式同样带上，方便本地复现自检逻辑）
  env.SMARTKB_DESKTOP_TOKEN = DESKTOP_TOKEN;
  return env;
}

// ── 等待后端就绪（并确认是自己拉起的那个后端）──
function httpGetJson(url, timeoutMs) {
  return new Promise((resolve) => {
    const req = http.get(url, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('error', (err) => resolve({ status: 0, error: err.message }));
    req.setTimeout(timeoutMs || 3000, () => {
      req.destroy();
      resolve({ status: 0, error: 'timeout' });
    });
  });
}

/**
 * 轮询直到确认后端端口上应答的是本次由 Electron 拉起的后端。
 *
 * 返回 { ok, info, reason }
 *  · owned=true            → 自家后端，正常继续
 *  · 全程连不上            → 超时（多半是后端起不来：端口被占、文件损坏）
 *  · 有应答但 owned 不为真 → 端口被另一个 SmartKBS 后端/Web 版占着
 *  · 404（老后端没有该接口）→ 放行但提示，避免升级中途"自检反而把应用锁死"
 */
async function waitForOwnBackend(timeoutMs) {
  const started = Date.now();
  const infoUrl = `${BACKEND_URL}/api/system/info?verify=${DESKTOP_TOKEN}`;
  let foreignSeenAt = 0;   // 第一次看到"不是自家后端"的时刻
  let legacySeen = false;  // 应答过但没有 /api/system/info（老版本后端）

  while (Date.now() - started < timeoutMs) {
    const res = await httpGetJson(infoUrl, 3000);
    if (res.status === 200) {
      let data = null;
      try { data = JSON.parse(res.body); } catch (e) { data = null; }
      if (data && data.owned === true) {
        return { ok: true, info: data };
      }
      if (data && typeof data.app_version !== 'undefined') {
        if (!foreignSeenAt) foreignSeenAt = Date.now();
        // 给自家后端一点启动时间：旧实例可能马上退出、端口随即释放
        if (Date.now() - foreignSeenAt > 15000) {
          return {
            ok: false,
            reason: `端口 ${BACKEND_PORT} 上是另一个后端在应答（版本 ${data.app_version || '未知'}，` +
              `构建 ${data.desktop_build || '无'}），不是本次启动的 SmartKBS。\n\n` +
              '请先彻底退出其它 SmartKBS 实例；如果这台机器还在用 IIS 跑 Web 版，请先停掉它，' +
              '或把 Web 版换到其它端口。',
          };
        }
      }
    } else if (res.status === 404 || res.status === 405) {
      legacySeen = true;
      const probe = await httpGetJson(`${BACKEND_URL}/`, 3000);
      if (probe.status === 200) {
        console.warn('[main] 后端没有 /api/system/info（较旧的构建），跳过身份自检');
        return { ok: true, info: null, legacy: true };
      }
    }
    await new Promise((r) => setTimeout(r, BACKEND_POLL_INTERVAL_MS));
  }

  if (legacySeen) return { ok: true, info: null, legacy: true };
  return {
    ok: false,
    reason: `后端服务启动超时（${Math.round(timeoutMs / 1000)} 秒内 ${BACKEND_URL} 没有就绪）。\n\n` +
      `常见原因：端口 ${BACKEND_PORT} 被其它程序占用；可设环境变量 SMARTKB_PORT 换端口；或上一次运行残留的 smartkb-backend.exe 还在跑。\n` +
      '处理：结束 SmartKBS 相关进程后重新打开；仍不行请重新安装。',
  };
}

// ── 启动后端 ──
function startBackend() {
  return new Promise((resolve, reject) => {
    const backendPath = getBackendPath();
    const backendArgs = getBackendArgs();
    const cwd = getBackendCwd();
    const env = getBackendEnv();

    console.log(`[main] 启动后端: ${backendPath} ${backendArgs.join(' ')}`);
    console.log(`[main] 工作目录: ${cwd}`);
    console.log(`[main] 前端路径: ${env.SMARTKB_FRONTEND_PATH || '默认'}`);
    console.log(`[main] 数据目录: ${env.SMARTKB_DATA_DIR || '默认'}`);

    backendProcess = spawn(backendPath, backendArgs, {
      cwd,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
    });

    // 收集启动日志（用于调试）
    let startupLog = '';

    backendProcess.stdout.on('data', (data) => {
      const text = data.toString();
      startupLog += text;
      console.log(`[backend:out] ${text.trim()}`);
    });

    backendProcess.stderr.on('data', (data) => {
      const text = data.toString();
      startupLog += text;
      console.log(`[backend:err] ${text.trim()}`);
    });

    backendProcess.on('error', (err) => {
      console.error(`[main] 后端进程启动失败:`, err.message);
      reject(err);
    });

    backendProcess.on('exit', (code, signal) => {
      console.log(`[main] 后端进程已退出 (code=${code}, signal=${signal})`);
      backendProcess = null;
    });

    // 等待后端 HTTP 服务就绪，并确认应答的是自己拉起的那个后端
    const check = SKIP_BACKEND_CHECK || !app.isPackaged
      ? httpGetJson(`${BACKEND_URL}/`, 3000).then((r) => ({
          ok: r.status > 0,
          reason: r.status > 0 ? '' : `后端没有响应：${r.error || r.status}`,
          skipped: true,
        }))
      : waitForOwnBackend(BACKEND_TIMEOUT_MS);

    check
      .then((result) => {
        if (!result.ok) {
          throw new Error(result.reason || '后端未就绪');
        }
        if (result.info) {
          console.log(
            `[main] 后端服务已就绪 ✓ v${result.info.app_version}` +
            ` build=${result.info.desktop_build || '-'} boot=${result.info.boot_id}`
          );
        } else {
          console.log('[main] 后端服务已就绪 ✓（未做身份自检）');
        }
        resolve();
      })
      .catch((err) => {
        console.error('[main] 后端启动失败:', err.message);
        // 终止后端进程
        killBackend();
        reject(err);
      });
  });
}

// ── 停止后端 ──
function killBackend() {
  if (backendProcess) {
    console.log('[main] 正在停止后端进程...');
    try {
      if (process.platform === 'win32') {
        // Windows 下使用 taskkill 确保进程树被终止
        spawn('taskkill', ['/pid', String(backendProcess.pid), '/f', '/t']);
      } else {
        backendProcess.kill('SIGTERM');
      }
    } catch (e) {
      console.error('[main] 停止后端时出错:', e.message);
    }
    backendProcess = null;
  }
}

// ── 创建主窗口 ──
function createMainWindow() {
  mainWindow = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 1024,
    minHeight: 600,
    title: 'SmartKBS 智慧教学平台',
    icon: path.join(__dirname, 'resources', 'icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
    },
    show: false, // 等待 ready-to-show 再显示，避免白屏
  });

  // 加载前端
  mainWindow.loadURL(BACKEND_URL);

  // 窗口打开策略
  //  · 同源页面（课件/练习/待办里的 /api/files/ 直链）：在应用内开子窗口。
  //    子窗口与主窗口共用同一个 session，Cookie 一起带过去，所以前端不必再把 JWT
  //    拼进 URL（见 frontend/src/api/client.ts authedFileUrl）。旧做法是交给系统浏览器，
  //    那边没有登录态，只好靠 ?token= 兜底 —— 等于把会话令牌写进地址栏和访问日志。
  //  · 第三方链接（升级下载页 / README 等）：仍交给系统默认浏览器。
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    let sameOrigin = false;
    try {
      sameOrigin = new URL(url).origin === new URL(mainWindow.webContents.getURL()).origin;
    } catch (e) {
      sameOrigin = false;
    }
    if (sameOrigin) {
      return {
        action: 'allow',
        overrideBrowserWindowOptions: {
          width: 1280,
          height: 800,
          minWidth: 900,
          minHeight: 600,
          autoHideMenuBar: true,
          webPreferences: {
            preload: path.join(__dirname, 'preload.js'),
            nodeIntegration: false,
            contextIsolation: true,
            sandbox: true,
          },
        },
      };
    }
    if (url.startsWith('http://') || url.startsWith('https://')) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  // 窗口准备好后再显示，避免白屏闪烁
  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
  });

  // 开发环境下打开 DevTools
  if (!app.isPackaged) {
    mainWindow.webContents.openDevTools();
  }

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  // 监听页面加载失败
  mainWindow.webContents.on('did-fail-load', (event, errorCode, errorDescription) => {
    console.error(`[main] 页面加载失败: ${errorDescription} (${errorCode})`);
  });
}

// ── 显示错误对话框 ──
function showErrorDialog(title, message) {
  dialog.showErrorBox(title, message);
  app.quit();
}

// ── 应用生命周期 ──
app.whenReady().then(async () => {
  // 移除默认菜单栏
  Menu.setApplicationMenu(null);

  // 检查后端可执行文件是否存在（生产环境）
  if (app.isPackaged) {
    const backendPath = getBackendPath();
    if (!fs.existsSync(backendPath)) {
      showErrorDialog(
        '启动失败',
        `后端程序文件不存在:\n${backendPath}\n\n请重新安装 SmartKBS。`
      );
      return;
    }
  }

  try {
    await startBackend();
    createMainWindow();
  } catch (err) {
    showErrorDialog(
      '启动失败',
      `无法启动 SmartKBS 后端服务:\n${err.message}\n\n请尝试重新安装或联系技术支持。`
    );
  }
});

app.on('window-all-closed', () => {
  killBackend();
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('before-quit', () => {
  killBackend();
});

app.on('will-quit', () => {
  killBackend();
});
