
// nameToWatch = The name of the form field to watch for changes
// predicatesAndFields - A list of pairs [(Predicate, [Fields])]
//  Predicate - A function f(v) where v is the value of nameToWatch and if f(v) is true it will show the fields in [Fields]
export function createFormFieldHiderChangeHandler(nameToWatch, predicatesAndFields)
{
    const n = structuredClone(nameToWatch)
    const p = structuredClone(predicatesAndFields)
    return function ()
    {
        var newVal = document.querySelector(`[name="${n}"]`).value;
        for (const pair of p)
        {
            const display = p[0](newVal) ? "block" : "none";
            for (const name of p[1]) {
                const row = document.querySelector('[data-field="' + name + '"]');
                if (row) { row.style.display = display; }
            }
        }
    };
}