export function MistralLogo() {
  const cells = [
    "#FFD800", null, null, null, "#FFD800",
    "#FFAF00", "#FFAF00", null, "#FFAF00", "#FFAF00",
    "#FF8205", null, "#FF8205", null, "#FF8205",
    "#FA500F", null, null, null, "#FA500F",
  ];
  return (
    <div className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[#141413]">
      <div className="grid grid-cols-5 gap-[1px]">
        {cells.map((color, idx) => (
          <span
            key={idx}
            className="block h-[3px] w-[3px]"
            style={color ? { backgroundColor: color } : undefined}
          />
        ))}
      </div>
    </div>
  );
}
