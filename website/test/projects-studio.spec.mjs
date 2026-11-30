import {test,expect} from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const frame=page=>page.frameLocator('iframe[title$="biosignal_studio_editor"]');
async function sync(page){await expect(frame(page).getByRole("status",{name:"Editor status"})).toContainText("synchronized with Python",{timeout:20000});}
async function downloadJSON(page,label){
  const event=page.waitForEvent("download");await page.getByRole("button",{name:label,exact:true}).click();
  const file=await event,stream=await file.createReadStream(),chunks=[];for await(const chunk of stream)chunks.push(chunk);
  return JSON.parse(Buffer.concat(chunks).toString());
}
async function projectsRoot(page,root){
  const input=page.getByRole("textbox",{name:"Workspace directory",exact:true});
  await input.fill(root);await input.press("Enter");
  await expect(input).toHaveValue(root);
}

test("Studio experiment saves immutable revisions and reopens graph/layout without executing",async({page,browser})=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),"biosignal-project-handoff-"));
  let recoveryContext;
  try{
    await page.goto("");await page.getByRole("link",{name:"Studio",exact:true}).click();
    await expect(frame(page).getByRole("button",{name:"Edit parameters for demo",exact:true})).toBeVisible({timeout:45000});
    await frame(page).getByRole("button",{name:"Edit parameters for demo",exact:true}).click();
    await frame(page).getByLabel("Parameter object (JSON)").fill('{"duration_s":12,"sfreq":500,"n_channels":3,"seed":7}');
    await frame(page).getByRole("button",{name:"Apply parameters",exact:true}).click();await sync(page);
    await frame(page).getByRole("button",{name:"Select all",exact:true}).click();
    await frame(page).getByLabel("Group name",{exact:true}).fill("Reproducible EEG");
    await frame(page).getByRole("button",{name:"Group selected",exact:true}).click();await sync(page);
    await page.getByRole("button",{name:"Run workflow",exact:true}).click();
    await expect(page.getByRole("heading",{name:"Execution results",exact:true})).toBeVisible();
    await page.getByRole("button",{name:"Save or open experiments in Projects",exact:true}).click();
    await expect(page.getByRole("heading",{name:"Projects",exact:true})).toBeVisible();
    await projectsRoot(page,root);
    await page.getByRole("textbox",{name:"New project title",exact:true}).fill("Synthetic EEG project");
    await page.getByRole("button",{name:"Create project",exact:true}).click();
    await page.getByRole("textbox",{name:"Experiment name",exact:true}).fill("reproducible-eeg");
    await page.getByRole("button",{name:"Save current Studio experiment",exact:true}).click();
    await expect(page.getByText("Saved Studio experiment revision 1; earlier revisions are preserved",{exact:true})).toBeVisible();
    const first=await downloadJSON(page,"Export experiment");
    expect(first.kind).toBe("biosignal_studio_experiment");expect(first.view.groups[0].name).toBe("Reproducible EEG");
    expect(first.workflow.nodes[0].parameters.seed).toBe(7);expect(Object.keys(first.view.positions)).toHaveLength(6);
    expect(first).not.toHaveProperty("results");
    await page.getByRole("button",{name:"Continue in Studio",exact:true}).click();
    await expect(page.getByText(/Saved configuration · Synthetic EEG project/)).toBeVisible();
    await frame(page).getByRole("button",{name:"Edit parameters for demo",exact:true}).click();
    await frame(page).getByLabel("Parameter object (JSON)").fill('{"duration_s":12,"sfreq":500,"n_channels":3,"seed":99}');
    await frame(page).getByRole("button",{name:"Apply parameters",exact:true}).click();await sync(page);
    await expect(page.getByText(/Unsaved changes · Synthetic EEG project/)).toBeVisible();
    await page.getByRole("button",{name:"Save or open experiments in Projects",exact:true}).click();
    await expect(page.getByRole("textbox",{name:"Workspace directory",exact:true})).toHaveValue(root);
    await expect(page.getByRole("textbox",{name:"Experiment name",exact:true})).toHaveValue("reproducible-eeg");
    await page.getByRole("button",{name:"Save current Studio experiment",exact:true}).click();
    await expect(page.getByText("Saved Studio experiment revision 2; earlier revisions are preserved",{exact:true})).toBeVisible();
    const project=fs.readdirSync(root).find(name=>/^[a-f0-9]{32}$/.test(name));
    expect(fs.readdirSync(path.join(root,project)).sort()).toEqual(["project.00000001.json","reproducible-eeg.00000001.json","reproducible-eeg.00000002.json"]);
    expect(JSON.parse(fs.readFileSync(path.join(root,project,"reproducible-eeg.00000001.json"),"utf8"))).toEqual(first);
    const revision=page.getByRole("combobox",{name:"Experiment revision",exact:true});
    // The success notice renders before the updated revision selector. Wait for
    // its new value before opening it so the rerender cannot close its popup.
    await expect.poll(()=>revision.evaluate(element=>element.value??element.textContent)).toContain("2");
    // Click the visible combobox rather than relying on ArrowDown to open it:
    // Streamlit can already have focus or be reconciling the new widget.
    const earlier=page.getByRole("option",{name:"1",exact:true});
    await expect(async()=>{
      if(!await earlier.isVisible()) await revision.click();
      await expect(earlier).toBeVisible({timeout:1500});
      await earlier.click({timeout:1500});
      await expect.poll(()=>revision.evaluate(element=>element.value??element.textContent),
                        {timeout:3000}).toBe("1");
    }).toPass({timeout:15000});
    await page.getByRole("button",{name:"Open experiment in Studio",exact:true}).click();
    await expect(frame(page).getByRole("button",{name:"Edit parameters for demo",exact:true})).toBeVisible();
    expect((await downloadJSON(page,"Download workflow")).nodes[0].parameters.seed).toBe(7);
    await expect(frame(page).getByRole("button",{name:"Select group Reproducible EEG",exact:true})).toBeVisible();
    await expect(page.getByRole("heading",{name:"Execution results",exact:true})).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Download execution manifest",exact:true})).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Run workflow",exact:true})).toBeEnabled();

    // A fresh browser session recovers from disk, not from editor/session memory.
    recoveryContext=await browser.newContext({viewport:{width:1440,height:1100}});const recovery=await recoveryContext.newPage();
    await recovery.goto(process.env.SITE_PLATFORM_URL);await recovery.getByRole("link",{name:"Projects",exact:true}).click();
    await projectsRoot(recovery,root);
    await recovery.getByRole("button",{name:"Open experiment in Studio",exact:true}).click();
    await expect(frame(recovery).getByRole("button",{name:"Edit parameters for demo",exact:true})).toBeVisible();
    expect((await downloadJSON(recovery,"Download workflow")).nodes[0].parameters.seed).toBe(99);
    await expect(frame(recovery).getByRole("button",{name:"Select group Reproducible EEG",exact:true})).toBeVisible();
    await expect(recovery.getByRole("heading",{name:"Execution results",exact:true})).toHaveCount(0);
  }finally{
    if(recoveryContext)await recoveryContext.close();fs.rmSync(root,{recursive:true,force:true});
  }
});
