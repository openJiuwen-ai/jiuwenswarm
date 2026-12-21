export const surface='application', backend='fixture';
export default async function({page,check}) {
  for (const prefix of ['api','extension-splash','webui']) await page.route(`/${prefix}/**`, r => r.fulfill({json:{}}));
  await page.goto('/');
  await page.getByTestId('chat-panel-input').waitFor({timeout:12000});
  const skip=page.getByText('跳过',{exact:true}).first();
  if(await skip.isVisible()) await skip.click();
  await page.evaluate(async()=>{
    const {useChatStore}=await import('/src/stores/index.ts');
    const chat=useChatStore.getState();
    chat.ensureRuntime('travel');
    chat.setActiveSessionId('travel');
    chat.enqueuePendingQuestion('travel',{request_id:'route',source:'ask_user_interrupt',questions:[{
      header:'出行',question:'请选择出行方式：\nA. 火车\nB. 飞机\nC. 自驾',options:[]
    }]});
  });
  const slot=page.getByTestId('interaction-slot-root');
  await slot.waitFor({timeout:5000});
  console.log(await slot.innerText(),await slot.locator('textarea').evaluateAll(nodes=>nodes.map(n=>n.placeholder)));
  await slot.getByText(/B\. 飞机/).click({timeout:4000});
  check(await slot.locator('.ix-option--selected').allInnerTexts(),['B. 飞机'],'点击 B 后单选生效');
  await slot.getByText('C. 自驾').click();
  check(await slot.locator('.ix-option--selected').allInnerTexts(),['C. 自驾'],'换选后只选 C');
}
