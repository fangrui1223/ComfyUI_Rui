import { app } from "../../../scripts/app.js";
import { ruiT } from "./rui_i18n.js";

const modeLabels = {
    cycle_shorter: ["顺序匹配，少的一侧循环", "In order, cycle shorter side"],
    strict_one_to_one: ["严格一一对应", "Strict one-to-one"],
    flat_by_folder: ["平铺图按组分配", "Assign one flat image per folder"],
};

const loopOutputLabels = {
    group_index: ["当前组编号", "Current group index"],
    group_item_index: ["组内编号", "Index within group"],
};

app.registerExtension({
    name: "rui.ImagePairPlan",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "RuiImagePairLoopStart") return;

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            const result = onConfigure?.apply(this, arguments);
            for (const [name, labels] of Object.entries(loopOutputLabels)) {
                if (nodeData.output_name?.includes(name) && !this.outputs.some(output => output.name === name)) {
                    this.addOutput(name, "INT", { localized_name: ruiT(...labels) });
                }
            }
            return result;
        };
    },
    nodeCreated(node) {
        if (node.constructor.nodeData?.name !== "RuiImagePairPlan") return;

        const mode = node.widgets?.find(widget => widget.name === "match_mode");
        if (!mode) return;
        mode.options.getOptionLabel = value =>
            Object.hasOwn(modeLabels, value) ? ruiT(...modeLabels[value]) : value;
    },
});
