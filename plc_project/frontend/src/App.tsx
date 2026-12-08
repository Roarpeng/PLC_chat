import React from "react";
import { BlueprintWorkspace } from "./shell/BlueprintWorkspace";

/**
 * 产品只有一个入口：自然语言对话驱动的项目蓝图工作台
 * （需求与资料 → 逻辑蓝图 → 实体 IO 绑定 → 生成博途工程 → 调试运行）。
 */
const App: React.FC = () => <BlueprintWorkspace />;

export default App;
export { App };
