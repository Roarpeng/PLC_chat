import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { PredicateComparison } from "./BlueprintMethods";

it("shows unknowns distinctly from a delayed release and a later mismatch alarm", () => {
  const outcome = {
    first_ms: { either: 300, both: null, mismatch: 2000 },
    divergence_ms: 300,
    intervals: [{ label:"未采样", a:null, b:false, duration_ms:500, either: null, both: null, mismatch: null, end_ms: 500 }],
  };
  const html = renderToStaticMarkup(<PredicateComparison target={{
    station:"ST60", name:"工具位", step:205, caption:"取走", expression:"NOT InPlace",
    inputs:["Left","Right"], rule:"either", stable_ms:300, mismatch_ms:2000,
    experiment:outcome, cases:[{label:"未采样",a:null,b:false,duration_ms:500,...outcome}],
  }}/>);
  expect(html).toContain("首次分歧　300 ms");
  expect(html).toContain("不一致报警　2000 ms");
  expect(html).toContain("未知");
  expect(html).toContain("缺测 / 0");
});
