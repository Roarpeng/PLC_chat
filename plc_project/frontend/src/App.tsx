import React from "react";
import { BlueprintWorkspace } from "./shell/BlueprintWorkspace";

/**
 * 产品只有一个入口：自然语言对话驱动的项目蓝图工作台
 * （需求与资料 → 逻辑蓝图 → 实体 IO 绑定 → 生成博途工程 → 调试运行）。
 */
class WorkspaceBoundary extends React.Component<React.PropsWithChildren, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <main className="bp-root bp-home">
        <div className="bp-home__content">
          <section className="bp-card" role="alert">
            <h2>工作台暂时无法显示</h2>
            <p>请重新打开项目，先核对资料列表和最近的版本，再决定是否重试上一次操作。</p>
            <div className="bp-card__actions">
              <button type="button" className="bp-primary" onClick={() => this.setState({ failed: false })}>
                重新打开项目
              </button>
              <button type="button" onClick={() => {
                localStorage.removeItem("af-blueprint-last-project");
                this.setState({ failed: false });
              }}>返回项目列表</button>
            </div>
          </section>
        </div>
      </main>
    );
  }
}

const App: React.FC = () => <WorkspaceBoundary><BlueprintWorkspace /></WorkspaceBoundary>;

export default App;
export { App };
