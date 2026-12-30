import { withPresentation } from './presentation.ts';
import titleRule from '@webui-resources/components/title.json';
import checkboxRule from '@webui-resources/components/checkbox.json';
import popoverRule from '@webui-resources/components/popover.json';
import modalRule from '@webui-resources/components/modal.json';
import { createCatalog, type WebUIComponentRule } from './types.ts';
import { boxRule } from './components/box.ts';
import { basicComponentRules } from './components/basic.ts';
import { webUISlots } from './slots.ts';
import { inputRule, passwordRule, textAreaRule } from './components/input.ts';
import { switchRule } from './components/switch.ts';
import { selectRule } from './components/select.ts';
import { selectItemRule } from './components/selectItem.ts';
import { treeSelectRule } from './components/treeSelect.ts';
import { sliderRule } from './components/slider.ts';
import { tabsRule } from './components/tabs.ts';
import { emptyRule } from './components/empty.ts';
import { imageRule } from './components/image.ts';
import { dividerRule } from './components/divider.ts';
import { cardRule } from './components/card.ts';
import { tagRule } from './components/tag.ts';
import { panelRule } from './components/panel.ts';
import { fileTreeRule } from './components/fileTree.ts';
import { filePreviewRule } from './components/filePreview.ts';
import { iframeRule } from './components/iframe.ts';
import { avatarRule } from './components/avatar.ts';
import { formRule, formItemRule } from './components/form.ts';
import { dropdownRule } from './components/dropdown.ts';
import { iconRule } from './components/icon.ts';
import { mediaSurfaceRule } from './components/mediaSurface.ts';
import { modeItemRule } from './components/modeItem.ts';
import { menuItemRule } from './components/menuItem.ts';
import { fileImportRule } from './components/fileImport.ts';
import { applicationSurfaceRule } from './components/applicationSurface.ts';

const components: WebUIComponentRule[] = [
  boxRule,
  ...basicComponentRules,
  titleRule as WebUIComponentRule,
  inputRule,
  passwordRule,
  textAreaRule,
  checkboxRule as WebUIComponentRule,
  modalRule as WebUIComponentRule,
  popoverRule as WebUIComponentRule,
  switchRule,
  selectRule,
  selectItemRule,
  treeSelectRule,
  sliderRule,
  tabsRule,
  emptyRule,
  imageRule,
  dividerRule,
  cardRule,
  tagRule,
  panelRule,
  fileTreeRule,
  filePreviewRule,
  iframeRule,
  avatarRule,
  formRule,
  formItemRule,
  dropdownRule,
  iconRule,
  mediaSurfaceRule,
  modeItemRule,
  menuItemRule,
  fileImportRule,
  applicationSurfaceRule,
];

function styledCatalog(page: boolean) {
  return createCatalog({ components: components.map((rule) => withPresentation(rule, page)), slots: webUISlots });
}

export const componentCatalog = styledCatalog(false);
export const pageComponentCatalog = styledCatalog(true);
