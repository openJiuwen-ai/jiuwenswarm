export const surface='application', backend='agent';
const marker='RouteChoiceTest';
const body='请选择出行方式：\n**A. 火车**\n**B. 飞机**\n**C. 自驾**';
const plainBody='请选择出行方式：\nA. 火车\nB. 飞机\nC. 自驾';
export const model={marker,steps:[
  {tool:'ask_user',args:{query:body}},
  {tool:'ask_user',args:{query:body}},
  {tool:'ask_user',args:{questions:[{header:'出行',question:plainBody,options:[{label:'高铁'},{label:'飞机'},{label:'Other'}]}]}},
  {text:'已收到出行选择'}
]};
export default async function({page,check,events}) {
  await page.setViewportSize({width:1900,height:980});
  await page.goto('/');
  await page.getByText('跳过',{exact:true}).first().click({timeout:25000});
  await page.getByTestId('chat-panel-input').fill(marker+' 请询问出行方式');
  await page.getByTestId('chat-panel-input-send').click();
  const slot=page.getByTestId('interaction-slot-root');
  await slot.waitFor({timeout:30000});

  const labels1=await slot.locator('[data-testid="interaction-slot-ix-option-label"]').allInnerTexts();
  const initialPlaceholders=await slot.locator('[data-testid="interaction-slot-ix-custom-input"]').evaluateAll(nodes=>nodes.map(n=>n.placeholder));
  let selectedAfterB1=[];
  let selectedCustom1=[];
  let placeholder1=null;
  if(labels1.length){
    await slot.getByText('B. 飞机',{exact:true}).click({timeout:15000});
    selectedAfterB1=await slot.locator('.ix-option--selected').allInnerTexts();
    await slot.getByTestId('interaction-slot-ix-option-custom').click();
    selectedCustom1=await slot.locator('.ix-option--selected').allInnerTexts();
    placeholder1=await slot.getByTestId('interaction-slot-ix-custom-input').getAttribute('placeholder');
  }
  await slot.getByTestId('interaction-slot-ix-custom-input').fill('我骑自行车');
  await slot.getByTestId('interaction-slot-ix-confirm-button').click();
  await slot.waitFor({state:'hidden',timeout:20000});

  await slot.waitFor({timeout:30000});
  const labels2=await slot.locator('[data-testid="interaction-slot-ix-option-label"]').allInnerTexts();
  let selectedAfterB2=[];
  let directInputCount=0;
  let selectedAfterDirectType=[];
  if(labels2.length){
    await slot.getByText('B. 飞机',{exact:true}).click({timeout:15000});
    selectedAfterB2=await slot.locator('.ix-option--selected').allInnerTexts();
    directInputCount=await slot.getByTestId('interaction-slot-ix-custom-input').count();
    await slot.getByTestId('interaction-slot-ix-custom-input').fill('我坐高铁');
    selectedAfterDirectType=await slot.locator('.ix-option--selected').allInnerTexts();
  } else {
    await slot.getByTestId('interaction-slot-ix-custom-input').fill('我坐高铁');
  }
  await slot.getByTestId('interaction-slot-ix-confirm-button').click();
  await slot.waitFor({state:'hidden',timeout:20000});

  await slot.waitFor({timeout:30000});
  await slot.getByText('飞机',{exact:true}).waitFor({timeout:20000});
  const structuredBody=await slot.locator('[data-testid="interaction-slot-ix-question"]').innerText();
  const structuredLabels=await slot.locator('[data-testid="interaction-slot-ix-option-label"]').allInnerTexts();
  await slot.getByText('飞机',{exact:true}).click({timeout:15000});
  const structuredSelected=await slot.locator('.ix-option--selected').allInnerTexts();
  await slot.getByTestId('interaction-slot-ix-confirm-button').click();
  await page.getByText('已收到出行选择',{exact:false}).first().waitFor({timeout:30000});

  const first=String(events[1].results.at(-1).content);
  const second=String(events[2].results.at(-1).content);
  const third=String(events[3].results.at(-1).content);

  check(labels1,['A. 火车','B. 飞机','C. 自驾'],'真实后端问题卡片正文选项可点击');
  check(initialPlaceholders,['没有合适的选项？输入您的答案...'],'正文选项下方保留自定义输入提示');
  check(selectedAfterB1,['B. 飞机'],'点击 B 后单选生效');
  check(selectedCustom1,['自定义'],'选择自定义后仅自定义激活');
  check(placeholder1,'没有合适的选项？输入您的答案...','自定义输入提示可见');
  check(first.includes('我骑自行车') && !first.includes("'B. 飞机'"),true,'模型收到自定义答案而非 B');
  check(labels2,['A. 火车','B. 飞机','C. 自驾'],'正文选项在第二轮同样可点击');
  check(selectedAfterB2,['B. 飞机'],'第二轮点击 B 后单选生效');
  check(directInputCount,1,'选中 B 后自定义输入框可直接输入');
  check(selectedAfterDirectType,['自定义'],'直接输入自定义后已选 B 被清除');
  check(second.includes('我坐高铁') && !second.includes("'B. 飞机'"),true,'选中 B 后直接输入自定义只提交自定义文本');
  check(structuredBody,plainBody,'结构化题保留原正文');
  check(structuredLabels,['高铁','飞机'],'结构化题不重复解析正文选项');
  check(structuredSelected,['飞机'],'结构化题现有选择行为保留');
  check(third.endsWith(': 飞机'),true,'模型收到结构化选项答案');
}
