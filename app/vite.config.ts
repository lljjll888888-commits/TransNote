import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Tauri 需要固定端口 + 不能自动改端口，否则 Rust 侧加载不到前端
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 1420,
    strictPort: true,
    watch: {
      // src-tauri 由 cargo 自己监听，避免 Vite 重复触发
      // data/ 是运行中 app 的数据目录（WebView2 会锁住 Cookies 等文件，监听它会 EBUSY 崩掉）
      ignored: ["**/src-tauri/**", "**/data/**", "**/runtime/**"],
    },
  },
  build: {
    target: "chrome110",
    minify: "esbuild",
    sourcemap: false,
  },
});
